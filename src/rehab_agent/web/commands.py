"""Offline slash-command execution and Markdown rendering for the local web UI."""

from __future__ import annotations

import logging
import shlex
from typing import Literal, TypedDict

from rehab_agent.application.commands import (
    SLASH_COMMANDS,
    allocate_new_session_id,
    parse_channels_add_args,
)
from rehab_agent.application.sessions import list_saved_sessions, validate_lookup_session_id
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.web.render import (
    format_gfm_cell as _cell,
)
from rehab_agent.web.render import (
    render_channels_table_md,
    render_context_md,
    render_exercise_card_md,
    render_exercises_list_md,
    render_kb_list_md,
    render_search_results_md,
    render_sessions_md,
    render_traces_md,
    render_usage_md,
)

WEB_SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = tuple(
    item for item in SLASH_COMMANDS if item[0] != "/quit"
)


class SlashCommandInfo(TypedDict):
    name: str
    arg_hint: str
    description: str


class SlashCommandResult(TypedDict):
    command: str
    title: str
    markdown: str
    status: Literal["ok", "error"]
    action: Literal["none", "switch_session", "new_session"]
    target_session_id: str | None
    refresh_sessions: bool


def list_web_slash_commands() -> list[SlashCommandInfo]:
    """Return metadata for slash commands supported by the web UI."""
    return [
        {"name": name, "arg_hint": arg_hint, "description": description}
        for name, arg_hint, description in WEB_SLASH_COMMANDS
    ]


def _result(
    *,
    command: str,
    title: str,
    markdown: str,
    status: Literal["ok", "error"] = "ok",
    action: Literal["none", "switch_session", "new_session"] = "none",
    target_session_id: str | None = None,
    refresh_sessions: bool = False,
) -> SlashCommandResult:
    return {
        "command": command,
        "title": title,
        "markdown": markdown,
        "status": status,
        "action": action,
        "target_session_id": target_session_id,
        "refresh_sessions": refresh_sessions,
    }


def _render_help() -> str:
    lines = [
        "Slash commands run **locally** (0 tokens, never sent to the model).",
        "",
        "| Command | Description |",
        "| --- | --- |",
    ]
    for cmd, arg_hint, desc in WEB_SLASH_COMMANDS:
        label = f"`{cmd} {arg_hint}`" if arg_hint else f"`{cmd}`"
        lines.append(f"| {label} | {_cell(desc)} |")
    return "\n".join(lines)


def _handle_channels(raw_cmd: str, arg: str, db: RehabDatabase) -> SlashCommandResult:
    if not arg or arg.lower() == "list":
        return _result(
            command=raw_cmd,
            title="Trusted YouTube Channels",
            markdown=render_channels_table_md(db),
        )

    try:
        tokens = shlex.split(arg)
    except ValueError:
        tokens = arg.split()

    action = tokens[0].lower()
    rest = tokens[1:]

    if action == "add":
        try:
            name, handle = parse_channels_add_args(rest)
            saved = db.upsert_trusted_channel(name=name, handle=handle)
        except ValueError as exc:
            return _result(
                command=raw_cmd,
                title="Trusted YouTube Channels",
                markdown=str(exc),
                status="error",
            )
        handle_str = f" (`{saved['handle']}`)" if saved["handle"] else ""
        return _result(
            command=raw_cmd,
            title="Trusted YouTube Channels",
            markdown=f"Saved trusted channel: **{saved['name']}**{handle_str}\n\n"
            f"{render_channels_table_md(db)}",
        )

    if action in ("remove", "rm", "delete"):
        target = " ".join(rest).strip()
        if not target:
            return _result(
                command=raw_cmd,
                title="Trusted YouTube Channels",
                markdown="Usage: `/channels remove <name|@handle>`",
                status="error",
            )
        if db.remove_trusted_channel(target):
            return _result(
                command=raw_cmd,
                title="Trusted YouTube Channels",
                markdown=(
                    f"Removed trusted channel: **{target}**\n\n{render_channels_table_md(db)}"
                ),
            )
        return _result(
            command=raw_cmd,
            title="Trusted YouTube Channels",
            markdown=f"Trusted channel `{target}` not found.",
            status="error",
        )

    return _result(
        command=raw_cmd,
        title="Trusted YouTube Channels",
        markdown="Usage: `/channels [list | add <name> [@handle] | remove <name|@handle>]`",
        status="error",
    )


def execute_web_slash_command(
    raw_input: str,
    *,
    session_id: str,
    settings: Settings,
    db: RehabDatabase,
) -> SlashCommandResult:
    """Execute a local slash command for the web UI without invoking the LLM."""
    cleaned = raw_input.strip()
    parts = cleaned.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/help":
        return _result(command=cleaned, title="Slash Commands", markdown=_render_help())

    if cmd == "/context":
        return _result(
            command=cleaned,
            title="Saved Patient Context",
            markdown=render_context_md(db),
        )

    if cmd == "/kb":
        kb = TopicKnowledgeBase(db, settings.kb_dir)
        if not arg:
            return _result(
                command=cleaned,
                title="Topic Knowledge Bases",
                markdown=render_kb_list_md(kb),
            )
        try:
            entry = kb.read_topic(arg)
        except (OSError, UnicodeDecodeError):
            logging.getLogger(__name__).exception("Failed to read Topic KB '%s'", arg)
            return _result(
                command=cleaned,
                title=f"Topic KB: {arg}",
                markdown=f"Failed to read Topic Knowledge Base `{arg}`. Check server logs for details.",
                status="error",
            )
        if entry is None:
            return _result(
                command=cleaned,
                title=f"Topic KB: {arg}",
                markdown=f"Topic Knowledge Base `{arg}` not found. Use `/kb` to list saved topics.",
                status="error",
            )
        body_parts: list[str] = []
        if entry.get("freshness_warning"):
            body_parts.append(f"> {entry['freshness_warning']}")
        body_parts.append(str(entry["content_md"]))
        return _result(
            command=cleaned,
            title=f"Topic KB: {entry['topic']}",
            markdown="\n\n".join(body_parts),
        )

    if cmd == "/exercises":
        if not arg:
            return _result(
                command=cleaned,
                title="Exercise Cards",
                markdown=render_exercises_list_md(db),
            )
        card = db.get_exercise_card(arg)
        if card is None:
            return _result(
                command=cleaned,
                title=f"Exercise Card: {arg}",
                markdown=f"Exercise Card `{arg}` not found. Use `/exercises` to list saved cards.",
                status="error",
            )
        return _result(
            command=cleaned,
            title=f"Exercise Card: {card['name']}",
            markdown=render_exercise_card_md(card),
        )

    if cmd == "/search":
        if not arg:
            return _result(
                command=cleaned,
                title="Local Knowledge Search",
                markdown="Usage: `/search <query>`",
                status="error",
            )
        kb = TopicKnowledgeBase(db, settings.kb_dir)
        try:
            hits = kb.search(arg)
        except ValueError as exc:
            return _result(
                command=cleaned,
                title="Local Knowledge Search",
                markdown=str(exc),
                status="error",
            )
        return _result(
            command=cleaned,
            title=f"Search: {arg}",
            markdown=render_search_results_md(arg, hits),
        )

    if cmd == "/channels":
        return _handle_channels(cleaned, arg, db)

    if cmd == "/usage":
        return _result(
            command=cleaned,
            title=f"Token Usage — {session_id}",
            markdown=render_usage_md(settings, session_id),
        )

    if cmd == "/traces":
        return _result(
            command=cleaned,
            title=f"Recent Tool Traces — {session_id}",
            markdown=render_traces_md(settings, session_id),
        )

    if cmd == "/sessions":
        return _result(
            command=cleaned,
            title="Saved Sessions",
            markdown=render_sessions_md(settings, session_id),
        )

    if cmd == "/resume":
        saved = list_saved_sessions(settings.sessions_dir)
        if not arg:
            if saved:
                listed = ", ".join(f"`{s}`" for s in saved)
                msg = (
                    f"Specify a session to resume (e.g. `/resume {saved[0]}`).\n\n"
                    f"**Saved sessions:** {listed}"
                )
            else:
                msg = "No saved sessions yet. Use `/new [name]` to start one."
            return _result(
                command=cleaned,
                title="Resume Session",
                markdown=msg,
                status="error",
            )
        target_id = validate_lookup_session_id(arg)
        if target_id is None or target_id not in saved:
            display_id = target_id or arg
            return _result(
                command=cleaned,
                title="Resume Session",
                markdown=(
                    f"Session `{display_id}` not found. "
                    "Use `/sessions` to list saved sessions or `/new [name]` to create one."
                ),
                status="error",
            )
        return _result(
            command=cleaned,
            title="Resumed Session",
            markdown=f"Resumed session `{target_id}`.",
            action="switch_session",
            target_session_id=target_id,
            refresh_sessions=True,
        )

    if cmd == "/new":
        saved = list_saved_sessions(settings.sessions_dir)
        try:
            new_id = allocate_new_session_id(arg, saved)
        except ValueError as exc:
            return _result(
                command=cleaned,
                title="New Session",
                markdown=str(exc),
                status="error",
            )
        return _result(
            command=cleaned,
            title="New Session",
            markdown=f"Started fresh session `{new_id}`.",
            action="new_session",
            target_session_id=new_id,
            refresh_sessions=True,
        )

    if cmd in ("/quit", "/exit", "/q"):
        return _result(
            command=cleaned,
            title="Stop Web Server",
            markdown=(
                "To stop the local web UI server, press `Ctrl+C` in the terminal running "
                "`rehab-agent web` (or simply close this browser tab)."
            ),
        )

    return _result(
        command=cleaned,
        title="Unknown Command",
        markdown=f"Unknown command `{cmd}`. Type `/help` for available commands.",
        status="error",
    )
