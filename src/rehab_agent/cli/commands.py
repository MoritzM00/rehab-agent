"""Typer CLI application and offline inspection subcommands."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from rehab_agent.application.sessions import resolve_trace_file
from rehab_agent.cli.render import (
    print_channels,
    print_context,
    print_exercise_card,
    print_exercises,
    print_kb,
    print_kb_entry,
    print_reset_preview,
    print_search_results,
    print_sessions,
    print_traces,
    print_usage,
)
from rehab_agent.config import Settings, load_settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.reset import (
    ResetScope,
    has_anything_to_reset,
    inspect_reset_scope,
    reset_local_data,
)

app = typer.Typer(
    name="rehab-agent",
    help="Local-first personalized physiotherapy & rehab agent CLI.",
    no_args_is_help=False,
)
channels_app = typer.Typer(
    name="channels",
    help="List or manage trusted YouTube channels for rehab & exercise video search.",
    no_args_is_help=False,
)
app.add_typer(channels_app, name="channels")

SessionOption = Annotated[
    str | None,
    typer.Option(
        "--session",
        "-s",
        help="Session ID to create or resume (e.g. 'shoulder-rehab').",
    ),
]
NoTraceOption = Annotated[
    bool,
    typer.Option(
        "--no-trace-output",
        help="Hide live tool-call lines in the CLI (traces still log to JSONL).",
    ),
]
TraceSessionArg = Annotated[
    str | None,
    typer.Argument(help="Session ID to inspect (defaults to the most recent trace)."),
]


@contextmanager
def _cli_error_guard(console: Console, *, label: str = "Error") -> Generator[None, None, None]:
    try:
        yield
    except (sqlite3.Error, OSError, UnicodeDecodeError, RuntimeError) as exc:
        console.print(f"[bold red]{label}:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc


def _load_storage() -> tuple[Console, Settings, RehabDatabase]:
    console = Console()
    with _cli_error_guard(console):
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
        if session and session.strip():
            console.print(f"[yellow]No trace file found for session '{escape(session)}'.[/yellow]")
            raise typer.Exit(code=1)
        console.print("[dim]No session trace files recorded yet.[/dim]")
        return None
    return resolved


def start_chat(*, session: str | None, no_trace_output: bool) -> None:
    """Lazy-load and start the interactive REPL so offline commands stay fast."""
    from rehab_agent.cli.repl import start_chat as run_chat

    console = Console()
    try:
        with _cli_error_guard(console):
            run_chat(session=session, no_trace_output=no_trace_output)
    except ValueError as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc


def start_web(
    *,
    host: str,
    port: int,
    session: str | None,
    open_browser: bool,
) -> None:
    """Lazy-load and start the local FastAPI web chat UI."""
    from rehab_agent.web.server import start_web_server

    start_web_server(
        host=host,
        port=port,
        session=session,
        open_browser=open_browser,
    )


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    session: SessionOption = None,
    no_trace_output: NoTraceOption = False,
) -> None:
    """Launch the interactive rehab-agent chat (default when no subcommand is given)."""
    if ctx.invoked_subcommand is None:
        start_chat(session=session, no_trace_output=no_trace_output)
        return
    if session is not None or no_trace_output:
        sub = ctx.invoked_subcommand
        if sub == "chat":
            hint = (
                "Place --session / --no-trace-output after the subcommand "
                "(e.g. `rehab-agent chat --session ...`)."
            )
        elif sub == "web" and not no_trace_output:
            hint = "Place --session after the subcommand (e.g. `rehab-agent web --session ...`)."
        else:
            hint = (
                f"`{escape(sub)}` does not accept --session / --no-trace-output; "
                "place them after the subcommand for `rehab-agent chat --session ...` "
                "or `rehab-agent web --session ...`."
            )
        Console().print(f"[bold red]Error:[/bold red] {hint}")
        raise typer.Exit(code=2)


@app.command()
def chat(
    session: SessionOption = None,
    no_trace_output: NoTraceOption = False,
) -> None:
    """Start or resume an interactive chat session."""
    start_chat(session=session, no_trace_output=no_trace_output)


@app.command()
def web(
    host: Annotated[
        str,
        typer.Option("--host", help="Bind address (keep 127.0.0.1 for local-only privacy)."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", "-p", min=1, max=65535, help="Local TCP port to listen on."),
    ] = 8000,
    session: SessionOption = None,
    no_open: Annotated[
        bool,
        typer.Option("--no-open", help="Do not automatically open the web UI in a browser."),
    ] = False,
) -> None:
    """Launch the local FastAPI web chat interface."""
    start_web(host=host, port=port, session=session, open_browser=not no_open)


@app.command()
def context() -> None:
    """Show saved diagnoses, latest plans, and recent check-ins in SQLite."""
    console, _, db = _load_storage()
    with _cli_error_guard(console):
        print_context(console, db)


@app.command()
def kb(
    slug: Annotated[
        str | None,
        typer.Argument(help="Optional topic slug to read and render as Markdown."),
    ] = None,
    reindex: Annotated[
        bool,
        typer.Option(
            "--reindex",
            "-r",
            help="Rebuild the local SQLite FTS5 search index from KB files and caches.",
        ),
    ] = False,
) -> None:
    """List saved Topic Knowledge Base entries, display a topic, or rebuild the FTS5 index."""
    if reindex and slug is not None:
        Console().print("[bold red]Error:[/bold red] Cannot combine a topic slug with --reindex.")
        raise typer.Exit(code=2)

    console, settings, db = _load_storage()
    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)

    with _cli_error_guard(console):
        if reindex:
            counts = topic_kb.reindex()
            console.print(
                "[green]Rebuilt local FTS5 index:[/green] "
                f"{counts['topics']} topic(s), {counts['exercises']} exercise(s), "
                f"{counts['videos']} video(s), {counts['papers']} paper(s)."
            )
            return

        if slug is None:
            print_kb(console, topic_kb)
            return

        entry = topic_kb.read_topic(slug)
    if entry is None:
        console.print(f"[yellow]Topic Knowledge Base '{escape(slug)}' not found.[/yellow]")
        raise typer.Exit(code=1)

    print_kb_entry(console, entry)


@app.command()
def exercises(
    slug: Annotated[
        str | None,
        typer.Argument(help="Optional exercise slug to inspect in full detail."),
    ] = None,
    area: Annotated[
        str | None,
        typer.Option("--area", "-a", help="Filter exercise list by body area (e.g. 'shoulder')."),
    ] = None,
) -> None:
    """List saved Exercise Cards, or inspect a single exercise card by slug."""
    if slug is not None and area is not None:
        Console().print("[bold red]Error:[/bold red] Cannot combine an exercise slug with --area.")
        raise typer.Exit(code=2)

    console, _, db = _load_storage()
    with _cli_error_guard(console):
        if slug is None:
            print_exercises(console, db, body_area=area)
            return
        card = db.get_exercise_card(slug)
    if card is None:
        console.print(f"[yellow]Exercise Card '{escape(slug)}' not found.[/yellow]")
        raise typer.Exit(code=1)

    print_exercise_card(console, card)


@app.command()
def search(
    query: Annotated[
        str,
        typer.Argument(help="Keywords to search across local KBs, exercises, videos, and papers."),
    ],
    scope: Annotated[
        str,
        typer.Option(
            "--scope",
            "-S",
            help="Scope to search: all, topics, exercises, videos, or papers.",
        ),
    ] = "all",
    limit: Annotated[
        int,
        typer.Option(
            "--limit",
            "-n",
            min=1,
            max=25,
            help="Maximum number of results to display.",
        ),
    ] = 10,
) -> None:
    """Run offline SQLite FTS5 search across all local knowledge."""
    console, settings, db = _load_storage()
    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)
    with _cli_error_guard(console):
        try:
            hits = topic_kb.search(query, scope=scope, limit=limit)
        except ValueError as exc:
            console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
    print_search_results(console, query, hits, scope=scope)


@app.command()
def sessions() -> None:
    """List saved local conversation sessions."""
    console = Console()
    with _cli_error_guard(console):
        settings = load_settings()
        print_sessions(console, settings.sessions_dir)


@app.command()
def usage(session: TraceSessionArg = None) -> None:
    """Show per-turn and cumulative token usage for a session."""
    console = Console()
    with _cli_error_guard(console):
        settings = load_settings()
        resolved = _resolve_trace_or_exit(console, settings.traces_dir, session)
        if resolved is None:
            return
        sid, trace_file = resolved
        print_usage(console, trace_file, sid)


@app.command()
def traces(session: TraceSessionArg = None) -> None:
    """Show recent tool-call traces for a session."""
    console = Console()
    with _cli_error_guard(console):
        settings = load_settings()
        resolved = _resolve_trace_or_exit(console, settings.traces_dir, session)
        if resolved is None:
            return
        _, trace_file = resolved
        print_traces(console, trace_file)


@app.command()
def reset(
    include_kb: Annotated[
        bool,
        typer.Option(
            "--include-kb",
            help=(
                "Also clear Topic Knowledge Bases and Exercise Cards "
                "(keeps paper/video caches and trusted YouTube channels)."
            ),
        ),
    ] = False,
    all_data: Annotated[
        bool,
        typer.Option(
            "--all",
            help=(
                "Wipe all local data including paper/video caches and custom "
                "trusted YouTube channels (re-seeds defaults)."
            ),
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Skip the interactive confirmation prompt."),
    ] = False,
) -> None:
    """Clear local personal data (default), optionally including Knowledge Base or caches."""
    console = Console()
    scope: ResetScope = "all" if all_data else ("kb" if include_kb else "personal")

    with _cli_error_guard(console, label="Reset failed"):
        settings = load_settings()
        counts = inspect_reset_scope(settings)

    if not has_anything_to_reset(counts, scope):
        console.print(
            f"[dim]Nothing to reset for scope '{escape(scope)}' in {escape(str(settings.data_dir))}.[/dim]"
        )
        return

    print_reset_preview(console, settings.data_dir, counts, scope)
    if not yes and not typer.confirm("Proceed with reset?", default=False):
        console.print("[dim]Reset cancelled.[/dim]")
        return

    with _cli_error_guard(console, label="Reset failed"):
        reset_local_data(settings, scope=scope)
    if scope == "personal":
        console.print(
            "[green]Reset complete.[/green] Cleared personal memory, sessions, traces, "
            "and CLI history. Topic KBs, Exercise Cards, caches, and trusted channels were kept."
        )
    elif scope == "kb":
        console.print(
            "[green]Reset complete.[/green] Cleared personal data, Topic KBs, and Exercise Cards. "
            "Cached papers, cached videos, and trusted channels were kept."
        )
    else:
        console.print(
            "[green]Reset complete.[/green] Cleared all local data and re-seeded default "
            "trusted YouTube channels."
        )


@channels_app.callback(invoke_without_command=True)
def _channels_root(ctx: typer.Context) -> None:
    """List configured trusted YouTube channels (default when no subcommand is given)."""
    if ctx.invoked_subcommand is None:
        console, _, db = _load_storage()
        with _cli_error_guard(console):
            print_channels(console, db)


@channels_app.command("list")
def channels_list() -> None:
    """List configured trusted YouTube channels."""
    console, _, db = _load_storage()
    with _cli_error_guard(console):
        print_channels(console, db)


@channels_app.command("add")
def channels_add(
    name: Annotated[
        str, typer.Argument(help="Display name of the YouTube channel (e.g. 'E3 Rehab').")
    ],
    handle: Annotated[
        str,
        typer.Option("--handle", "-H", help="YouTube handle (e.g. '@E3Rehab')."),
    ] = "",
    channel_id: Annotated[
        str,
        typer.Option("--channel-id", help="Optional YouTube channel ID (e.g. 'UC...')."),
    ] = "",
    focus: Annotated[
        str,
        typer.Option("--focus", "-f", help="Short note on the channel's rehab/training focus."),
    ] = "",
) -> None:
    """Add or update a trusted YouTube channel."""
    console, _, db = _load_storage()
    with _cli_error_guard(console):
        try:
            saved = db.upsert_trusted_channel(
                name=name,
                handle=handle,
                channel_id=channel_id,
                focus=focus,
            )
        except ValueError as exc:
            console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
    handle_str = f" ({escape(saved['handle'])})" if saved["handle"] else ""
    console.print(
        f"[green]Saved trusted channel:[/green] [bold]{escape(saved['name'])}[/bold]{handle_str}"
    )


@channels_app.command("remove")
def channels_remove(
    identifier: Annotated[
        str,
        typer.Argument(help="Channel name, @handle, or channel ID to remove."),
    ],
) -> None:
    """Remove a trusted YouTube channel."""
    console, _, db = _load_storage()
    with _cli_error_guard(console):
        removed = db.remove_trusted_channel(identifier)
    if not removed:
        console.print(f"[yellow]Trusted channel '{escape(identifier)}' not found.[/yellow]")
        raise typer.Exit(code=1)
    console.print(f"[green]Removed trusted channel:[/green] [bold]{escape(identifier)}[/bold]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
