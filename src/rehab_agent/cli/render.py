"""Rich terminal views for banners, context snapshots, KB tables, traces, and usage."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from rehab_agent.cli.sessions import list_saved_sessions
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KBTopicDetail
from rehab_agent.tracing import read_trace_events, summarize_session_usage

SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("/context", "", "Show saved diagnoses, latest plans, and recent check-ins in SQLite"),
    ("/kb", "[slug]", "List saved Topic Knowledge Bases, or view one by slug"),
    ("/channels", "[add|remove]", "List or manage trusted YouTube channels"),
    ("/usage", "", "Show per-turn and cumulative token usage for the current session"),
    ("/traces", "", "Show recent tool-call traces for the current session"),
    ("/sessions", "", "List saved local conversation sessions"),
    ("/resume", "<name>", "Resume an existing saved conversation session"),
    ("/new", "[name]", "Start a fresh session (optionally with a custom name)"),
    ("/help", "", "Show this help table"),
    ("/quit", "", "Exit rehab-agent"),
)


def _styled_table(title: str) -> Table:
    return Table(title=title, show_header=True, header_style="bold cyan")


def print_banner(console: Console, settings: Settings, session_id: str) -> None:
    console.print(
        Panel.fit(
            f"[bold cyan]Rehab Agent[/bold cyan] [dim](Strands Agents + {settings.gemini_model_id})[/dim]\n"
            f"[dim]Session:[/dim] [bold]{session_id}[/bold]   "
            f"[dim]Local DB:[/dim] {settings.db_path}\n"
            f"[yellow]Note:[/yellow] Bring a doctor's diagnosis (not a diagnostic tool). "
            f"Keep inputs anonymized on the Gemini Free Tier.\n"
            f"[dim]Type /help for commands, Tab to autocomplete, Alt+Enter or Ctrl+J for newline, /quit to exit.[/dim]",
            border_style="cyan",
        )
    )


def print_help(console: Console) -> None:
    table = _styled_table("CLI Commands")
    table.add_column("Command", style="bold")
    table.add_column("Description")
    for cmd, arg_hint, description in SLASH_COMMANDS:
        label = f"{cmd} {arg_hint}".strip()
        table.add_row(label, description)
    console.print(table)


def print_sessions(console: Console, sessions_dir: Path) -> None:
    saved = list_saved_sessions(sessions_dir)
    if saved:
        console.print("[bold]Saved sessions:[/bold] " + ", ".join(saved))
    else:
        console.print("[dim]No saved sessions yet.[/dim]")


def print_context(console: Console, db: RehabDatabase) -> None:
    snapshot = db.get_patient_snapshot(include_resolved=True)
    if not snapshot:
        console.print("[dim]No conditions saved in local SQLite memory yet.[/dim]")
        return

    for item in snapshot:
        c = item["condition"]
        plan = item["latest_plan"]
        checkins = item["recent_checkins"]

        lines = [
            f"[bold]Diagnosis:[/bold] {c['diagnosis']} (ID #{c['id']})",
            f"[bold]Area / Side:[/bold] {c['body_area']} ({c['side']})  |  [bold]Status:[/bold] {c['status']}",
        ]
        if c["onset_notes"]:
            lines.append(f"[bold]History:[/bold] {c['onset_notes']}")
        if c["doctor_precautions"]:
            lines.append(f"[bold]Doctor Precautions:[/bold] {c['doctor_precautions']}")
        if c["equipment"]:
            lines.append(f"[bold]Equipment:[/bold] {c['equipment']}")

        if plan:
            sources = ", ".join(plan.get("cited_sources") or []) or "none recorded"
            lines.append(
                f"[bold]Latest Plan:[/bold] v{plan['version']} — {plan['title']} "
                f"[dim](sources: {sources})[/dim]"
            )
        else:
            lines.append("[bold]Latest Plan:[/bold] [dim]none saved yet[/dim]")

        if checkins:
            latest = checkins[0]
            lines.append(
                f"[bold]Last Check-in ({latest['created_at']}):[/bold] "
                f"pain during={latest['pain_during']}, pain 24h={latest['pain_24h']} — "
                f"{latest['notes'] or latest['completed_summary'] or 'logged'}"
            )

        console.print(Panel("\n".join(lines), border_style="green"))


def print_kb(console: Console, kb: TopicKnowledgeBase) -> None:
    topics = kb.list_topics()
    if not topics:
        console.print(f"[dim]No Topic Knowledge Bases saved yet in {kb.kb_dir}.[/dim]")
        return

    table = _styled_table(f"Topic Knowledge Bases ({kb.kb_dir})")
    table.add_column("Slug", style="bold", no_wrap=True)
    table.add_column("Topic")
    table.add_column("Rev", justify="right", style="dim")
    table.add_column("Evidence Tier")
    table.add_column("Sources", justify="right")
    table.add_column("Verified")
    table.add_column("Status")

    for item in topics:
        if not item["file_exists"]:
            status = "[bold red]missing file[/bold red]"
        elif item["is_stale"]:
            status = f"[bold yellow]stale ({item['age_days']}d)[/bold yellow]"
        elif item["is_low_evidence"]:
            status = "[yellow]fresh · lower tier[/yellow]"
        else:
            status = f"[green]fresh ({item['age_days']}d)[/green]"

        table.add_row(
            str(item["slug"]),
            str(item["topic"]),
            f"r{item['revision']}",
            str(item["evidence_tier"]),
            str(item["source_count"]),
            str(item["last_verified_at"]),
            status,
        )

    console.print(table)


def print_kb_entry(console: Console, entry: KBTopicDetail) -> None:
    if entry.get("freshness_warning"):
        console.print(Panel(str(entry["freshness_warning"]), border_style="yellow"))
    console.print(Markdown(str(entry["content_md"])))


def print_channels(console: Console, db: RehabDatabase) -> None:
    channels = db.list_trusted_channels()
    if not channels:
        console.print(
            "[dim]No trusted YouTube channels configured. "
            "Use `rehab-agent channels add <name> --handle @Handle` or `/channels add <name> @Handle`.[/dim]"
        )
        return

    table = _styled_table("Trusted YouTube Channels")
    table.add_column("Name", style="bold", no_wrap=True)
    table.add_column("Handle", style="cyan")
    table.add_column("Focus")
    table.add_column("Channel ID", style="dim")

    for ch in channels:
        table.add_row(
            ch["name"],
            ch["handle"] or "-",
            ch["focus"] or "-",
            ch["channel_id"] or "(auto-resolve)",
        )

    console.print(table)


def print_traces(console: Console, trace_file: Path) -> None:
    events = read_trace_events(trace_file, limit=None)
    tool_events = [e for e in events if e.get("event") in ("tool_start", "tool_end")][-25:]
    if not tool_events:
        console.print(f"[dim]No tool traces recorded yet ({trace_file}).[/dim]")
        return

    table = _styled_table(f"Recent Tool Traces ({trace_file.name})")
    table.add_column("Time", style="dim")
    table.add_column("Event")
    table.add_column("Tool", style="bold")
    table.add_column("Details")

    for ev in tool_events:
        ts = str(ev.get("timestamp", ""))[11:19]
        etype = str(ev.get("event", ""))
        raw_tname = str(ev.get("tool_name", ""))
        tname = f"{ev.get('agent', 'subagent')}:{raw_tname}" if ev.get("is_subagent") else raw_tname
        if etype == "tool_start":
            details = str(ev.get("tool_input", ""))[:120]
        else:
            dur = ev.get("duration_ms")
            status = ev.get("status", "ok")
            details = f"status={status}" + (f", {dur}ms" if dur is not None else "")
            if ev.get("error"):
                details += f" | error={ev['error']}"
        table.add_row(ts, etype, tname, details)

    console.print(table)


def print_usage(console: Console, trace_file: Path, session_id: str) -> None:
    summary = summarize_session_usage(trace_file)
    totals = summary["totals"]
    turns = summary["turns"]
    if not turns:
        console.print("[dim]No token usage recorded for this session yet.[/dim]")
        return

    table = _styled_table(f"Token Usage — {session_id}")
    table.add_column("Turn", justify="right", style="dim")
    table.add_column("Time", style="dim")
    table.add_column("Cycles", justify="right")
    table.add_column("Input", justify="right")
    table.add_column("Output", justify="right")
    table.add_column("Cache Read", justify="right", style="dim")
    table.add_column("Total", justify="right", style="bold")

    for t in turns:
        ts = str(t.get("timestamp", ""))[11:19]
        cyc = str(t["cycles"]) if t.get("cycles") is not None else "-"
        table.add_row(
            str(t["turn"]),
            ts,
            cyc,
            f"{t['input_tokens']:,}",
            f"{t['output_tokens']:,}",
            f"{t['cache_read_tokens']:,}",
            f"{t['total_tokens']:,}",
        )

    table.add_section()
    table.add_row(
        "Sum",
        f"{totals['turn_count']} turns",
        "",
        f"{totals['input_tokens']:,}",
        f"{totals['output_tokens']:,}",
        f"{totals['cache_read_tokens']:,}",
        f"{totals['total_tokens']:,}",
        style="bold green",
    )
    console.print(table)
    if totals["latest_context_size"] is not None:
        sub_note = (
            f" · includes {totals['subagent_tokens']:,} researcher sub-agent tokens"
            if totals.get("subagent_tokens", 0) > 0
            else ""
        )
        console.print(
            f"[dim]Latest context size: {totals['latest_context_size']:,} tokens{sub_note}[/dim]"
        )
    elif totals.get("subagent_tokens", 0) > 0:
        console.print(
            f"[dim]Includes {totals['subagent_tokens']:,} researcher sub-agent tokens[/dim]"
        )
