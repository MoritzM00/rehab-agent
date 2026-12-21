"""Shared slash-command argument parsing and session allocation helpers for CLI and Web."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from rehab_agent.application.sessions import default_session_id, validate_lookup_session_id

SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("/context", "", "Show saved diagnoses, latest plans, and recent check-ins in SQLite"),
    ("/kb", "[slug]", "List saved Topic Knowledge Bases, or view one by slug"),
    ("/exercises", "[slug]", "List saved Exercise Cards, or view one by slug"),
    ("/search", "<query>", "Search local KBs, Exercise Cards, cached videos, and papers"),
    ("/channels", "[add|remove]", "List or manage trusted YouTube channels"),
    ("/usage", "", "Show per-turn and cumulative token usage for the current session"),
    ("/traces", "", "Show recent tool-call traces for the current session"),
    ("/sessions", "", "List saved local conversation sessions"),
    ("/resume", "<name>", "Resume an existing saved conversation session"),
    ("/new", "[name]", "Start a fresh session (optionally with a custom name)"),
    ("/help", "", "Show this help table"),
    ("/quit", "", "Exit rehab-agent"),
)


def parse_channels_add_args(tokens: Sequence[str]) -> tuple[str, str]:
    """Parse `/channels add <name> [@handle]` tokens into `(name, handle)` or raise ValueError."""
    if not tokens:
        raise ValueError("Usage: /channels add <name> [@handle]")
    if len(tokens) == 1 and tokens[0].startswith("@"):
        raise ValueError(
            "Please provide a channel name before the @handle. "
            "Usage: /channels add <name> [@handle]"
        )

    handle = ""
    if len(tokens) >= 2 and tokens[-1].startswith("@"):
        handle = tokens[-1]
        name = " ".join(tokens[:-1]).strip()
    else:
        name = " ".join(tokens).strip()

    if not name or name.startswith("@"):
        raise ValueError("Usage: /channels add <name> [@handle]")
    if handle and not handle.lstrip("@").strip():
        raise ValueError("Invalid @handle. Usage: /channels add <name> [@handle]")
    return name, handle


def allocate_new_session_id(raw_name: str, existing_sessions: Collection[str]) -> str:
    """Allocate a unique session ID for `/new [name]`, refusing collisions on named sessions."""
    existing = set(existing_sessions)
    cleaned_arg = raw_name.strip()
    if cleaned_arg:
        new_id = validate_lookup_session_id(cleaned_arg)
        if new_id is None:
            raise ValueError("Invalid session name: use letters, digits, hyphens, or underscores.")
        if new_id in existing:
            raise ValueError(
                f"Session '{new_id}' already exists. "
                f"Use /resume {new_id} to continue it, or choose a different name."
            )
        return new_id

    base_id = default_session_id()
    new_id = base_id
    suffix = 2
    while new_id in existing:
        new_id = f"{base_id}-{suffix}"
        suffix += 1
    return new_id
