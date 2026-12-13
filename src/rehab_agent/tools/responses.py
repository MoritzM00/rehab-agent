"""Shared JSON response formatters for Strands @tool functions."""

from __future__ import annotations

import json


def tool_json(status: str, **payload: object) -> str:
    """Serialize a structured tool response with a consistent top-level status."""
    return json.dumps({"status": status, **payload}, indent=2)


def tool_error(message: str) -> str:
    """Serialize a standard tool error payload."""
    return tool_json("error", error=message)
