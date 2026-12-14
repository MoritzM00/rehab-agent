"""Offline slash-command execution and Markdown rendering for the local web UI."""

from __future__ import annotations

import shlex
from typing import Literal, TypedDict

from rehab_agent.cli.render import SLASH_COMMANDS
from rehab_agent.cli.sessions import (
    default_session_id,
    list_saved_sessions,
    sanitize_session_id,
)
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import read_trace_events, summarize_session_usage
from rehab_agent.web.render_knowledge import (
    format_gfm_cell as _cell,
)
from rehab_agent.web.render_knowledge import (
    render_exercise_card_md,
    render_exercises_list_md,
    render_kb_list_md,
    render_search_results_md,
)
from rehab_agent.web.sessions import list_session_summaries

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


def _render_context(db: RehabDatabase) -> str:
    snapshot = db.get_patient_snapshot(include_resolved=True)
    if not snapshot:
        return "No conditions saved in local SQLite memory yet."

    sections: list[str] = []
    for item in snapshot:
        c = item["condition"]
        plan = item["latest_plan"]
        checkins = item["recent_checkins"]

        lines = [
            f"### {c['diagnosis']} (ID #{c['id']})",
            f"- **Area / Side:** {c['body_area']} ({c['side']}) · **Status:** `{c['status']}`",
        ]
        if c["onset_notes"]:
            lines.append(f"- **History:** {c['onset_notes']}")
        if c["doctor_precautions"]:
            lines.append(f"- **Doctor Precautions:** {c['doctor_precautions']}")
        if c["equipment"]:
            lines.append(f"- **Equipment:** {c['equipment']}")

        if plan:
            sources = ", ".join(f"`{s}`" for s in (plan.get("cited_sources") or [])) or "none"
            lines.append(f"- **Latest Plan:** v{plan['version']} — {plan['title']} ({sources})")
        else:
            lines.append("- **Latest Plan:** none saved yet")

        if checkins:
            latest = checkins[0]
            summary = latest["notes"] or latest["completed_summary"] or "logged"
            lines.append(
                f"- **Last Check-in ({latest['created_at']}):** "
                f"pain during={latest['pain_during']}, pain 24h={latest['pain_24h']} — {summary}"
            )

        sections.append("\n".join(lines))

    return "\n\n---\n\n".join(sections)


def _render_channels_table(db: RehabDatabase) -> str:
    channels = db.list_trusted_channels()
    if not channels:
        return (
            "No trusted YouTube channels configured. "
            "Use `/channels add <name> [@handle]` to add one."
        )

    lines = [
        "| Name | Handle | Focus | Channel ID |",
        "| --- | --- | --- | --- |",
    ]
    for ch in channels:
        handle = f"`{_cell(ch['handle'])}`" if ch["handle"] else "-"
        cid = f"`{_cell(ch['channel_id'])}`" if ch["channel_id"] else "(auto-resolve)"
        lines.append(f"| **{_cell(ch['name'])}** | {handle} | {_cell(ch['focus'])} | {cid} |")
    return "\n".join(lines)


def _handle_channels(raw_cmd: str, arg: str, db: RehabDatabase) -> SlashCommandResult:
    if not arg or arg.lower() == "list":
        return _result(
            command=raw_cmd,
            title="Trusted YouTube Channels",
            markdown=_render_channels_table(db),
        )

    try:
        tokens = shlex.split(arg)
    except ValueError:
        tokens = arg.split()

    action = tokens[0].lower()
    rest = tokens[1:]

    if action == "add":
        if not rest:
            return _result(
                command=raw_cmd,
                title="Trusted YouTube Channels",
                markdown="Usage: `/channels add <name> [@handle]`",
                status="error",
            )
        handle = ""
        if len(rest) >= 2 and rest[-1].startswith("@"):
            handle = rest[-1]
            name = " ".join(rest[:-1]).strip()
        else:
            name = " ".join(rest).strip()
        if not name:
            return _result(
                command=raw_cmd,
                title="Trusted YouTube Channels",
                markdown="Usage: `/channels add <name> [@handle]`",
                status="error",
            )
        try:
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
            f"{_render_channels_table(db)}",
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
                markdown=f"Removed trusted channel: **{target}**\n\n{_render_channels_table(db)}",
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


def _render_usage(settings: Settings, session_id: str) -> str:
    trace_file = settings.traces_dir / f"trace_{session_id}.jsonl"
    summary = summarize_session_usage(trace_file)
    totals = summary["totals"]
    turns = summary["turns"]
    if not turns:
        return f"No token usage recorded for session `{session_id}` yet."

    lines = [
        "| Turn | Time | Cycles | Input | Output | Cache Read | Total |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for t in turns:
        ts = str(t.get("timestamp", ""))[11:19] or "-"
        cyc = str(t["cycles"]) if t["cycles"] is not None else "-"
        lines.append(
            f"| {t['turn']} | {ts} | {cyc} | {t['input_tokens']:,} | "
            f"{t['output_tokens']:,} | {t['cache_read_tokens']:,} | **{t['total_tokens']:,}** |"
        )
    lines.append(
        f"| **Sum** | {totals['turn_count']} turns | - | **{totals['input_tokens']:,}** | "
        f"**{totals['output_tokens']:,}** | {totals['cache_read_tokens']:,} | "
        f"**{totals['total_tokens']:,}** |"
    )

    notes: list[str] = []
    if totals["latest_context_size"] is not None:
        notes.append(f"Latest context size: **{totals['latest_context_size']:,}** tokens")
    if totals.get("subagent_tokens", 0) > 0:
        notes.append(f"includes **{totals['subagent_tokens']:,}** researcher sub-agent tokens")
    if notes:
        lines.extend(["", " · ".join(notes)])
    return "\n".join(lines)


def _render_traces(settings: Settings, session_id: str) -> str:
    trace_file = settings.traces_dir / f"trace_{session_id}.jsonl"
    events = read_trace_events(trace_file, limit=None)
    tool_events = [e for e in events if e.get("event") in ("tool_start", "tool_end")][-25:]
    if not tool_events:
        return f"No tool traces recorded yet for session `{session_id}`."

    lines = [
        "| Time | Event | Tool | Details |",
        "| --- | --- | --- | --- |",
    ]
    for ev in tool_events:
        ts = str(ev.get("timestamp", ""))[11:19] or "-"
        etype = str(ev.get("event", ""))
        raw_tname = str(ev.get("tool_name", ""))
        tname = f"{ev.get('agent', 'subagent')}:{raw_tname}" if ev.get("is_subagent") else raw_tname
        if etype == "tool_start":
            details = _cell(ev.get("tool_input", ""), max_chars=120)
        else:
            dur = ev.get("duration_ms")
            status = ev.get("status", "ok")
            parts = [f"status={status}"]
            if dur is not None:
                parts.append(f"{dur}ms")
            if ev.get("error"):
                parts.append(f"error={ev['error']}")
            details = _cell(", ".join(parts), max_chars=120)
        lines.append(f"| {ts} | `{etype}` | `{_cell(tname)}` | {details} |")
    return "\n".join(lines)


def _render_sessions(settings: Settings, active_session_id: str) -> str:
    summaries = list_session_summaries(settings.sessions_dir, settings.traces_dir)
    if not summaries:
        return "No saved sessions yet."

    lines = [
        "| Session | Messages | Tokens | Preview |",
        "| --- | --- | --- | --- |",
    ]
    for s in summaries:
        sid = s["session_id"]
        label = f"`{sid}` *(active)*" if sid == active_session_id else f"`{sid}`"
        lines.append(
            f"| {label} | {s['message_count']} | {s['total_tokens']:,} | "
            f"{_cell(s['preview'], max_chars=70)} |"
        )
    lines.extend(["", "Use `/resume <name>` to switch or `/new [name]` to start a fresh session."])
    return "\n".join(lines)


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
            markdown=_render_context(db),
        )

    if cmd == "/kb":
        kb = TopicKnowledgeBase(db, settings.kb_dir)
        if not arg:
            return _result(
                command=cleaned,
                title="Topic Knowledge Bases",
                markdown=render_kb_list_md(kb),
            )
        entry = kb.read_topic(arg)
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
            markdown=_render_usage(settings, session_id),
        )

    if cmd == "/traces":
        return _result(
            command=cleaned,
            title=f"Recent Tool Traces — {session_id}",
            markdown=_render_traces(settings, session_id),
        )

    if cmd == "/sessions":
        return _result(
            command=cleaned,
            title="Saved Sessions",
            markdown=_render_sessions(settings, session_id),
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
        target_id = sanitize_session_id(arg)
        if target_id not in saved:
            return _result(
                command=cleaned,
                title="Resume Session",
                markdown=(
                    f"Session `{target_id}` not found. "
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
        new_id = sanitize_session_id(arg) if arg else default_session_id()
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
