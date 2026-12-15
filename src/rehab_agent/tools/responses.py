"""Shared JSON response formatters and secret redaction helpers for Strands @tool functions."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

import httpx

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s'\"<>)\]]+", re.IGNORECASE)


def tool_json(status: str, **payload: object) -> str:
    """Serialize a structured tool response with a consistent top-level status."""
    return json.dumps({"status": status, **payload}, indent=2)


def tool_error(message: str) -> str:
    """Serialize a standard tool error payload."""
    return tool_json("error", error=message)


def _safe_request_url(exc: httpx.HTTPError) -> str | None:
    try:
        request = exc.request
    except RuntimeError:
        return None
    if request is None:
        return None
    return str(request.url.copy_with(userinfo=None, query=None, fragment=None))


def format_http_error(exc: httpx.HTTPError) -> str:
    """Format an httpx error without leaking URL credentials or query parameters."""
    safe_url = _safe_request_url(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        reason = exc.response.reason_phrase
        detail = f"{status_code} {reason}".strip()
        return f"{detail} for {safe_url}" if safe_url else detail
    if isinstance(exc, httpx.RequestError):
        if safe_url:
            return f"{type(exc).__name__} for {safe_url}"
        return type(exc).__name__
    return type(exc).__name__


def _strip_url_secrets(match: re.Match[str]) -> str:
    raw = match.group(0)
    try:
        url = httpx.URL(raw)
    except Exception:
        return raw.split("?", 1)[0].split("#", 1)[0]
    return str(url.copy_with(userinfo=None, query=None, fragment=None))


def redact_secrets(text: str, *, secrets: Sequence[str | None] = ()) -> str:
    """Strip configured secrets and URL credentials/query parameters from error text."""
    sanitized = _URL_IN_TEXT_RE.sub(_strip_url_secrets, text)
    unique_secrets = sorted(
        {s.strip() for s in secrets if s and s.strip()},
        key=len,
        reverse=True,
    )
    for secret in unique_secrets:
        sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized
