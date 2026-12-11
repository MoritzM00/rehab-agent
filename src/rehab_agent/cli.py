"""Interactive Rich CLI for rehab-agent."""

from __future__ import annotations

import argparse
import re
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from rehab_agent.agent import create_rehab_agent
from rehab_agent.config import Settings, load_settings
from rehab_agent.db import RehabDatabase
from rehab_agent.kb import TopicKnowledgeBase
from rehab_agent.tracing import SimpleTraceHook, read_trace_events, summarize_session_usage

_SESSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _sanitize_session_id(raw: str) -> str:
    cleaned = _SESSION_SAFE_RE.sub("-", raw.strip()).strip("-")
    return cleaned or _default_session_id()


def _default_session_id() -> str:
    return f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def _list_saved_sessions(sessions_dir: Path) -> list[str]:
    if not sessions_dir.exists():
        return []
    session_ids: list[str] = []
    for entry in sorted(sessions_dir.iterdir()):
        if entry.is_dir() and entry.name.startswith("session_"):
            session_ids.append(entry.name.removeprefix("session_"))
        elif entry.is_dir():
            session_ids.append(entry.name)
    return session_ids


def _print_banner(console: Console, settings: Settings, session_id: str) -> None:
    console.print(
        Panel.fit(
            f"[bold cyan]Rehab Agent[/bold cyan] [dim](Strands Agents + {settings.gemini_model_id})[/dim]\n"
            f"[dim]Session:[/dim] [bold]{session_id}[/bold]   "
            f"[dim]Local DB:[/dim] {settings.db_path}\n"
            f"[yellow]Note:[/yellow] Bring a doctor's diagnosis (not a diagnostic tool). "
            f"Keep inputs anonymized on the Gemini Free Tier.\n"
            f"[dim]Type /help for commands, or /quit to exit.[/dim]",
            border_style="cyan",
        )
    )


def _print_help(console: Console) -> None:
    table = Table(title="CLI Commands", show_header=True, header_style="bold cyan")
    table.add_column("Command", style="bold")
    table.add_column("Description")
    table.add_row("/context", "Show saved diagnoses, latest plans, and recent check-ins in SQLite")
    table.add_row("/kb", "List saved Topic Knowledge Base Markdown files and freshness status")
    table.add_row("/usage", "Show per-turn and cumulative token usage for the current session")
    table.add_row("/traces", "Show recent tool-call traces for the current session")
    table.add_row("/sessions", "List saved local conversation sessions")
    table.add_row("/new [name]", "Start a fresh session (optionally with a custom name)")
    table.add_row("/help", "Show this help table")
    table.add_row("/quit", "Exit rehab-agent")
    console.print(table)


def _print_context(console: Console, db: RehabDatabase) -> None:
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


def _print_kb(console: Console, kb: TopicKnowledgeBase) -> None:
    topics = kb.list_topics()
    if not topics:
        console.print(f"[dim]No Topic Knowledge Bases saved yet in {kb.kb_dir}.[/dim]")
        return

    table = Table(
        title=f"Topic Knowledge Bases ({kb.kb_dir})",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Slug", style="bold")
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


def _print_traces(console: Console, trace_hook: SimpleTraceHook) -> None:
    events = read_trace_events(trace_hook.trace_file, limit=None)
    tool_events = [e for e in events if e.get("event") in ("tool_start", "tool_end")][-25:]
    if not tool_events:
        console.print(f"[dim]No tool traces recorded yet ({trace_hook.trace_file}).[/dim]")
        return

    table = Table(
        title=f"Recent Tool Traces ({trace_hook.trace_file.name})",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Time", style="dim")
    table.add_column("Event")
    table.add_column("Tool", style="bold")
    table.add_column("Details")

    for ev in tool_events:
        ts = str(ev.get("timestamp", ""))[11:19]
        etype = str(ev.get("event", ""))
        tname = str(ev.get("tool_name", ""))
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


def _print_usage(console: Console, trace_hook: SimpleTraceHook) -> None:
    summary = summarize_session_usage(trace_hook.trace_file)
    totals = summary["totals"]
    turns = summary["turns"]
    if not turns:
        console.print("[dim]No token usage recorded for this session yet.[/dim]")
        return

    table = Table(
        title=f"Token Usage — {trace_hook.session_id}",
        show_header=True,
        header_style="bold cyan",
    )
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
        console.print(f"[dim]Latest context size: {totals['latest_context_size']:,} tokens[/dim]")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="rehab-agent",
        description="Local-first personalized physiotherapy & rehab agent CLI.",
    )
    parser.add_argument(
        "--session",
        "-s",
        default=None,
        help="Session ID to create or resume (e.g. 'shoulder-rehab').",
    )
    parser.add_argument(
        "--no-trace-output",
        action="store_true",
        help="Hide live tool-call lines in the CLI (traces still log to JSONL).",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    session_id = _sanitize_session_id(args.session) if args.session else _default_session_id()

    try:
        agent, trace_hook = create_rehab_agent(
            settings=settings,
            db=db,
            session_id=session_id,
            console=console,
            show_traces_in_cli=not args.no_trace_output,
        )
    except ValueError as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        raise SystemExit(1) from exc

    _print_banner(console, settings, session_id)

    while True:
        try:
            user_input = console.input("\n[bold green]you>[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Goodbye![/dim]")
            break

        if not user_input:
            continue

        if user_input.startswith("/"):
            parts = user_input.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""

            if cmd in ("/quit", "/exit", "/q"):
                console.print("[dim]Goodbye![/dim]")
                break
            if cmd == "/help":
                _print_help(console)
                continue
            if cmd == "/context":
                _print_context(console, db)
                continue
            if cmd == "/kb":
                _print_kb(console, kb)
                continue
            if cmd == "/usage":
                _print_usage(console, trace_hook)
                continue
            if cmd == "/traces":
                _print_traces(console, trace_hook)
                continue
            if cmd == "/sessions":
                sessions = _list_saved_sessions(settings.sessions_dir)
                if sessions:
                    console.print("[bold]Saved sessions:[/bold] " + ", ".join(sessions))
                else:
                    console.print("[dim]No saved sessions yet.[/dim]")
                continue
            if cmd == "/new":
                session_id = _sanitize_session_id(arg) if arg else _default_session_id()
                agent, trace_hook = create_rehab_agent(
                    settings=settings,
                    db=db,
                    session_id=session_id,
                    console=console,
                    show_traces_in_cli=not args.no_trace_output,
                )
                console.print(f"[cyan]Started fresh session:[/cyan] [bold]{session_id}[/bold]")
                continue

            console.print(f"[yellow]Unknown command '{cmd}'. Type /help for options.[/yellow]")
            continue

        console.print()
        try:
            result = agent(user_input)
            reply_text = str(result).strip()
            if reply_text:
                console.print()
                console.print(Markdown(reply_text))
            usage_summary = summarize_session_usage(trace_hook.trace_file)
            if usage_summary["turns"]:
                last = usage_summary["turns"][-1]
                tot = usage_summary["totals"]
                console.print(
                    f"\n[dim]tokens: {last['input_tokens']:,} in · "
                    f"{last['output_tokens']:,} out · {last['total_tokens']:,} turn "
                    f"(session total: {tot['total_tokens']:,})[/dim]"
                )
        except Exception as exc:
            console.print(f"\n[bold red]Error running agent:[/bold red] {exc}")


if __name__ == "__main__":
    main()
