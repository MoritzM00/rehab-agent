"""Typer CLI application and offline inspection subcommands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from rehab_agent.cli.render import (
    print_context,
    print_kb,
    print_sessions,
    print_traces,
    print_usage,
)
from rehab_agent.cli.repl import start_chat
from rehab_agent.cli.terminal import resolve_trace_file
from rehab_agent.config import Settings, load_settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase

app = typer.Typer(
    name="rehab-agent",
    help="Local-first personalized physiotherapy & rehab agent CLI.",
    no_args_is_help=False,
)


def _load_storage() -> tuple[Console, Settings, RehabDatabase]:
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    return console, settings, RehabDatabase(settings.db_path)


def _resolve_trace_or_exit(
    console: Console,
    traces_dir: Path,
    session: str | None,
) -> tuple[str, Path] | None:
    resolved = resolve_trace_file(traces_dir, session)
    if resolved is None:
        if session:
            console.print(f"[yellow]No trace file found for session '{session}'.[/yellow]")
            raise typer.Exit(code=1)
        console.print("[dim]No session trace files recorded yet.[/dim]")
        return None
    return resolved


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    session: Annotated[
        str | None,
        typer.Option(
            "--session", "-s", help="Session ID to create or resume (e.g. 'shoulder-rehab')."
        ),
    ] = None,
    no_trace_output: Annotated[
        bool,
        typer.Option(
            "--no-trace-output",
            help="Hide live tool-call lines in the CLI (traces still log to JSONL).",
        ),
    ] = False,
) -> None:
    """Launch the interactive rehab-agent chat (default when no subcommand is given)."""
    if ctx.invoked_subcommand is None:
        start_chat(session=session, no_trace_output=no_trace_output)


@app.command()
def chat(
    session: Annotated[
        str | None,
        typer.Option(
            "--session", "-s", help="Session ID to create or resume (e.g. 'shoulder-rehab')."
        ),
    ] = None,
    no_trace_output: Annotated[
        bool,
        typer.Option(
            "--no-trace-output",
            help="Hide live tool-call lines in the CLI (traces still log to JSONL).",
        ),
    ] = False,
) -> None:
    """Start or resume an interactive chat session."""
    start_chat(session=session, no_trace_output=no_trace_output)


@app.command()
def context() -> None:
    """Show saved diagnoses, latest plans, and recent check-ins in SQLite."""
    console, _, db = _load_storage()
    print_context(console, db)


@app.command()
def kb(
    slug: Annotated[
        str | None,
        typer.Argument(help="Optional topic slug to read and render as Markdown."),
    ] = None,
) -> None:
    """List saved Topic Knowledge Base entries, or display a specific topic."""
    console, settings, db = _load_storage()
    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)

    if slug is None:
        print_kb(console, topic_kb)
        return

    entry = topic_kb.read_topic(slug)
    if entry is None:
        console.print(f"[yellow]Topic Knowledge Base '{slug}' not found.[/yellow]")
        raise typer.Exit(code=1)

    if entry.get("freshness_warning"):
        console.print(Panel(str(entry["freshness_warning"]), border_style="yellow"))
    console.print(Markdown(str(entry["content_md"])))


@app.command()
def sessions() -> None:
    """List saved local conversation sessions."""
    console = Console()
    settings = load_settings()
    print_sessions(console, settings.sessions_dir)


@app.command()
def usage(
    session: Annotated[
        str | None,
        typer.Argument(help="Session ID to inspect (defaults to the most recent trace)."),
    ] = None,
) -> None:
    """Show per-turn and cumulative token usage for a session."""
    console = Console()
    settings = load_settings()
    resolved = _resolve_trace_or_exit(console, settings.traces_dir, session)
    if resolved is None:
        return
    sid, trace_file = resolved
    print_usage(console, trace_file, sid)


@app.command()
def traces(
    session: Annotated[
        str | None,
        typer.Argument(help="Session ID to inspect (defaults to the most recent trace)."),
    ] = None,
) -> None:
    """Show recent tool-call traces for a session."""
    console = Console()
    settings = load_settings()
    resolved = _resolve_trace_or_exit(console, settings.traces_dir, session)
    if resolved is None:
        return
    _, trace_file = resolved
    print_traces(console, trace_file)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
