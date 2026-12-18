"""HTTP security headers, Host/Origin/Sec-Fetch-Site guards for the local web UI."""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import RequestResponseEndpoint

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1", "testserver")
LAN_HOST_SENTINEL = "<lan>"

_ALLOWED_API_FETCH_SITES = frozenset({"", "same-origin", "none"})


def is_lan_hostname(hostname: str) -> bool:
    """Return True for private/loopback/link-local IP literals and local mDNS (.local) names."""
    cleaned = hostname.strip().lower().strip("[]")
    if not cleaned:
        return False
    if cleaned == "localhost" or cleaned.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local)


def parse_host_header(raw_host: str) -> tuple[str, str] | None:
    """Strictly parse an HTTP Host header into (hostname_lower, normalized_netloc) or None."""
    cleaned = raw_host.strip()
    if (
        not cleaned
        or any(ch in cleaned for ch in ("/", "?", "#", "@", "\\"))
        or any(ch.isspace() for ch in cleaned)
    ):
        return None
    try:
        parsed = urlparse(f"http://{cleaned}")
        port = parsed.port
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path or parsed.params or parsed.query or parsed.fragment:
        return None
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return None
    if ":" in hostname:
        netloc = f"[{hostname}]:{port}" if port is not None else f"[{hostname}]"
    else:
        netloc = f"{hostname}:{port}" if port is not None else hostname
    return hostname, netloc


def parse_origin_header(raw_origin: str) -> tuple[str, str] | None:
    """Strictly parse an HTTP Origin header into (hostname_lower, normalized_netloc) or None."""
    cleaned = raw_origin.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return None
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path or parsed.params or parsed.query or parsed.fragment:
        return None
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return None
    if ":" in hostname:
        netloc = f"[{hostname}]:{port}" if port is not None else f"[{hostname}]"
    else:
        netloc = f"{hostname}:{port}" if port is not None else hostname
    return hostname, netloc


def normalize_allowed_hosts(allowed_hosts: Sequence[str] | None) -> frozenset[str]:
    """Normalize allowed hostnames into a lowercase frozenset."""
    hosts = allowed_hosts if allowed_hosts is not None else DEFAULT_ALLOWED_HOSTS
    normalized: set[str] = set()
    for host in hosts:
        cleaned = host.strip().lower()
        if not cleaned:
            continue
        if cleaned == "*":
            normalized.add("*")
        else:
            normalized.add(cleaned.strip("[]"))
    return frozenset(normalized)


def apply_security_headers(response: Response, *, is_api: bool) -> Response:
    """Attach strict browser security headers (and no-store on API responses)."""
    response.headers["Content-Security-Policy"] = CSP_HEADER
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if is_api:
        existing_cc = response.headers.get("Cache-Control", "")
        if not existing_cc:
            response.headers["Cache-Control"] = "no-store"
        elif "no-store" not in existing_cc.lower():
            response.headers["Cache-Control"] = f"{existing_cc}, no-store"
    return response


def install_security_middleware(
    app: FastAPI,
    *,
    allowed_hosts: Sequence[str] | None = None,
) -> None:
    """Register Host, Origin, Sec-Fetch-Site, and response security header middleware."""
    allowed_host_set = normalize_allowed_hosts(allowed_hosts)
    allow_any_host = "*" in allowed_host_set
    allow_lan_hosts = LAN_HOST_SENTINEL in allowed_host_set

    @app.middleware("http")
    async def _security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
        is_api = request.url.path.startswith("/api/")
        raw_host = request.headers.get("host", "")
        parsed_host = parse_host_header(raw_host)
        if parsed_host is None:
            return apply_security_headers(
                JSONResponse(status_code=403, content={"detail": "Forbidden host."}),
                is_api=is_api,
            )

        request_hostname, request_netloc = parsed_host
        host_allowed = (
            allow_any_host
            or request_hostname in allowed_host_set
            or (allow_lan_hosts and is_lan_hostname(request_hostname))
        )
        if not host_allowed:
            return apply_security_headers(
                JSONResponse(status_code=403, content={"detail": "Forbidden host."}),
                is_api=is_api,
            )

        if is_api:
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site not in _ALLOWED_API_FETCH_SITES:
                return apply_security_headers(
                    JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-site requests are not allowed."},
                    ),
                    is_api=True,
                )

            origin = request.headers.get("origin", "").strip()
            if origin:
                parsed_origin = parse_origin_header(origin)
                if (
                    parsed_origin is None
                    or (not allow_any_host and parsed_origin[0] not in allowed_host_set)
                    or parsed_origin[1] != request_netloc
                ):
                    return apply_security_headers(
                        JSONResponse(
                            status_code=403,
                            content={"detail": "Cross-origin requests are not allowed."},
                        ),
                        is_api=True,
                    )

        response = await call_next(request)
        return apply_security_headers(response, is_api=is_api)
