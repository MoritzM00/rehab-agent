"""Shared JSON response formatters for Strands @tool functions."""

from __future__ import annotations

import json

import httpx


def tool_json(status: str, **payload: object) -> str:
    """Serialize a structured tool response with a consistent top-level status."""
    return json.dumps({"status": status, **payload}, indent=2)


def tool_error(message: str) -> str:
    """Serialize a standard tool error payload."""
    return tool_json("error", error=message)


def format_http_error(exc: httpx.HTTPError) -> str:
    """Format an httpx error without leaking URL query parameters (API keys, emails)."""
    if isinstance(exc, httpx.HTTPStatusError):
        safe_url = exc.request.url.copy_with(query=None, fragment=None)
        status_code = exc.response.status_code
        reason = exc.response.reason_phrase
        detail = f"{status_code} {reason}".strip()
        return f"{detail} for {safe_url}"
    if isinstance(exc, httpx.RequestError):
        try:
            safe_url = exc.request.url.copy_with(query=None, fragment=None)
        except RuntimeError:
            return type(exc).__name__
        return f"{type(exc).__name__} for {safe_url}"
    return type(exc).__name__
