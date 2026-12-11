"""Interactive Rich + prompt_toolkit + Typer CLI for rehab-agent."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table

from rehab_agent.agent import create_rehab_agent
from rehab_agent.config import Settings, load_settings
from rehab_agent.db import RehabDatabase
from rehab_agent.kb import TopicKnowledgeBase
from rehab_agent.tracing import SimpleTraceHook, read_trace_events, summarize_session_usage

app = typer.Typer(
    name="rehab-agent",
    help="Local-first personalized physiotherapy & rehab agent CLI.",
    no_args_is_help=False,
)

_SESSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")

_SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("/context", "", "Show saved diagnoses, latest plans, and recent check-ins in SQLite"),
    ("/kb", "", "List saved Topic Knowledge Base Markdown files and freshness status"),
    ("/usage", "", "Show per-turn and cumulative token usage for the current session"),
    ("/traces", "", "Show recent tool-call traces for the current session"),
    ("/sessions", "", "List saved local conversation sessions"),
    ("/resume", "<name>", "Resume an existing saved conversation session"),
    ("/new", "[name]", "Start a fresh session (optionally with a custom name)"),
    ("/help", "", "Show this help table"),
    ("/quit", "", "Exit rehab-agent"),
)

_PROMPT_STYLE = Style.from_dict(
    {
        "prompt": "bold ansigreen",
        "bottom-toolbar": "noreverse ansibrightblack",
        "bottom-toolbar.text": "noreverse ansibrightblack",
        "bottom-toolbar.key": "noreverse bold ansicyan",
        "completion-menu": "bg:#1e293b #e2e8f0",
        "completion-menu.completion.current": "bg:#0ea5e9 #0f172a bold",
        "completion-menu.meta.completion": "bg:#1e293b #94a3b8",
        "completion-menu.meta.completion.current": "bg:#0284c7 #f8fafc",
    }
)


@dataclass
class _SessionState:
    session_id: str
    agent: Any
    trace_hook: SimpleTraceHook
    session_tokens: int = 0
    context_size: int | None = None


class _RichMarkdownStreamHandler:
    """Strands callback_handler that streams Markdown live inside a Rich Live viewport.

    Displays a Thinking spinner before the first token and while tools run. Uses
    ``transient=True`` and ``vertical_overflow="ellipsis"`` so streaming never glitches on
    responses taller than the terminal; when the turn completes, the full Markdown is printed
    once into scrollback.
    """

    def __init__(self, console: Console) -> None:
        self._console = console
        self._live: Live | None = None
        self._buffer: list[str] = []

    @contextmanager
    def turn(self) -> Generator[None, None, None]:
        self._buffer = []
        spinner = Spinner("dots", text="[cyan]Thinking...[/cyan]")
        with Live(
            spinner,
            console=self._console,
            refresh_per_second=12,
            transient=True,
            vertical_overflow="ellipsis",
        ) as live:
            self._live = live
            try:
                yield
            finally:
                self._live = None
                self._buffer = []

    def __call__(self, **kwargs: Any) -> None:
        if self._live is None:
            return

        event = kwargs.get("event")
        tool_use = (
            event.get("contentBlockStart", {}).get("start", {}).get("toolUse")
            if isinstance(event, dict)
            else None
        )
        if tool_use:
            preamble = "".join(self._buffer).strip()
            if preamble:
                self._console.print(Markdown(preamble))
                self._buffer = []
            self._live.update(Spinner("dots", text="[cyan]Thinking...[/cyan]"))
            return

        data = kwargs.get("data")
        if isinstance(data, str) and data:
            self._buffer.append(data)
            self._live.update(Markdown("".join(self._buffer)))


class _PrivateFileHistory(FileHistory):
    """FileHistory wrapper that enforces owner-only (0600) permissions on disk."""

    def __init__(self, path: Path) -> None:
        self._path = path
        if path.exists():
            path.chmod(0o600)
        super().__init__(str(path))

    def store_string(self, string: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        is_new = not self._path.exists()
        if is_new:
            fd = os.open(self._path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            os.close(fd)
        super().store_string(string)
        if is_new:
            self._path.chmod(0o600)


class _SlashCommandCompleter(Completer):
    """Tab-completes slash commands and saved session names for /resume."""

    def __init__(self, sessions_dir: Path) -> None:
        self._sessions_dir = sessions_dir

    def get_completions(self, document: Document, complete_event: Any) -> Iterable[Completion]:
        text = document.text_before_cursor
        if not text.startswith("/"):
            return

        if " " not in text:
            lowered = text.lower()
            for cmd, arg_hint, description in _SLASH_COMMANDS:
                if cmd.startswith(lowered):
                    display = f"{cmd} {arg_hint}".strip()
                    yield Completion(
                        cmd,
                        start_position=-len(text),
                        display=display,
                        display_meta=description,
                    )
            return

        cmd_part, _, arg_part = text.partition(" ")
        if cmd_part.lower() == "/resume":
            prefix = arg_part.lstrip()
            for session_id in _list_saved_sessions(self._sessions_dir):
                if session_id.startswith(prefix):
                    yield Completion(
                        session_id,
                        start_position=-len(prefix),
                        display_meta="saved session",
                    )


def _build_key_bindings() -> KeyBindings:
    """Create key bindings where Alt+Enter or Ctrl+J inserts a newline."""
    kb = KeyBindings()

    @kb.add("escape", "enter")
    @kb.add("c-j")
    def _insert_newline(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    return kb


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


def _resolve_trace_file(traces_dir: Path, session: str | None) -> tuple[str, Path] | None:
    """Resolve a session's trace JSONL file, defaulting to the most recently updated trace."""
    if not traces_dir.exists():
        return None
    if session is not None:
        sid = _sanitize_session_id(session)
        candidate = traces_dir / f"trace_{sid}.jsonl"
        return (sid, candidate) if candidate.is_file() else None

    candidates = [p for p in traces_dir.glob("trace_*.jsonl") if p.is_file()]
    if not candidates:
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    sid = latest.stem.removeprefix("trace_")
    return sid, latest


def _print_banner(console: Console, settings: Settings, session_id: str) -> None:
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


def _print_help(console: Console) -> None:
    table = Table(title="CLI Commands", show_header=True, header_style="bold cyan")
    table.add_column("Command", style="bold")
    table.add_column("Description")
    for cmd, arg_hint, description in _SLASH_COMMANDS:
        label = f"{cmd} {arg_hint}".strip()
        table.add_row(label, description)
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


def _print_traces(console: Console, trace_file: Path) -> None:
    events = read_trace_events(trace_file, limit=None)
    tool_events = [e for e in events if e.get("event") in ("tool_start", "tool_end")][-25:]
    if not tool_events:
        console.print(f"[dim]No tool traces recorded yet ({trace_file}).[/dim]")
        return

    table = Table(
        title=f"Recent Tool Traces ({trace_file.name})",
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


def _print_usage(console: Console, trace_file: Path, session_id: str) -> None:
    summary = summarize_session_usage(trace_file)
    totals = summary["totals"]
    turns = summary["turns"]
    if not turns:
        console.print("[dim]No token usage recorded for this session yet.[/dim]")
        return

    table = Table(
        title=f"Token Usage — {session_id}",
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


def _create_prompt_session(
    settings: Settings,
    state: _SessionState,
) -> PromptSession[str]:
    """Create a prompt_toolkit session with private history, completion, and status bar."""

    def _bottom_toolbar() -> FormattedText:
        parts: list[tuple[str, str]] = [
            ("class:bottom-toolbar.key", f" {state.session_id} "),
            ("class:bottom-toolbar.text", f"· {settings.gemini_model_id} "),
        ]
        if state.context_size is not None:
            parts.append(("class:bottom-toolbar.text", f"· ctx: {state.context_size:,} tok "))
        if state.session_tokens > 0:
            parts.append(("class:bottom-toolbar.text", f"· total: {state.session_tokens:,} tok "))
        parts.append(
            (
                "class:bottom-toolbar.text",
                "· Tab: complete · Alt+Enter/Ctrl+J: newline · /help",
            )
        )
        return FormattedText(parts)

    return PromptSession(
        history=_PrivateFileHistory(settings.history_path),
        completer=_SlashCommandCompleter(settings.sessions_dir),
        complete_while_typing=True,
        key_bindings=_build_key_bindings(),
        bottom_toolbar=_bottom_toolbar,
        style=_PROMPT_STYLE,
    )


def _session_token_stats(trace_hook: SimpleTraceHook) -> tuple[int, int | None]:
    summary = summarize_session_usage(trace_hook.trace_file)
    totals = summary["totals"]
    raw_ctx = totals.get("latest_context_size")
    ctx = int(raw_ctx) if isinstance(raw_ctx, int) else None
    return int(totals["total_tokens"]), ctx


def _run_repl(
    *,
    console: Console,
    settings: Settings,
    db: RehabDatabase,
    kb: TopicKnowledgeBase,
    state: _SessionState,
    create_agent_for_session: Callable[[str], tuple[Any, SimpleTraceHook]],
    read_input: Callable[[], str],
    stream_handler: _RichMarkdownStreamHandler | None = None,
) -> None:
    """Run the interactive chat loop until EOF, KeyboardInterrupt, or /quit."""
    active_stream = stream_handler or _RichMarkdownStreamHandler(console)
    while True:
        try:
            user_input = read_input().strip()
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
                _print_usage(console, state.trace_hook.trace_file, state.trace_hook.session_id)
                continue
            if cmd == "/traces":
                _print_traces(console, state.trace_hook.trace_file)
                continue
            if cmd == "/sessions":
                sessions = _list_saved_sessions(settings.sessions_dir)
                if sessions:
                    console.print("[bold]Saved sessions:[/bold] " + ", ".join(sessions))
                else:
                    console.print("[dim]No saved sessions yet.[/dim]")
                continue
            if cmd == "/resume":
                sessions = _list_saved_sessions(settings.sessions_dir)
                if not arg:
                    if sessions:
                        console.print(
                            "[yellow]Specify a session to resume (e.g. /resume "
                            f"{sessions[0]}).[/yellow]\n"
                            "[bold]Saved sessions:[/bold] " + ", ".join(sessions)
                        )
                    else:
                        console.print(
                            "[dim]No saved sessions yet. Use /new [name] to start one.[/dim]"
                        )
                    continue
                target_id = _sanitize_session_id(arg)
                if target_id not in sessions:
                    console.print(
                        f"[yellow]Session '{target_id}' not found. "
                        "Use /sessions to list saved sessions or /new to create one.[/yellow]"
                    )
                    continue
                state.session_id = target_id
                state.agent, state.trace_hook = create_agent_for_session(target_id)
                state.session_tokens, state.context_size = _session_token_stats(state.trace_hook)
                console.print(f"[cyan]Resumed session:[/cyan] [bold]{target_id}[/bold]")
                continue
            if cmd == "/new":
                new_id = _sanitize_session_id(arg) if arg else _default_session_id()
                state.session_id = new_id
                state.agent, state.trace_hook = create_agent_for_session(new_id)
                state.session_tokens, state.context_size = _session_token_stats(state.trace_hook)
                console.print(f"[cyan]Started fresh session:[/cyan] [bold]{new_id}[/bold]")
                continue

            console.print(f"[yellow]Unknown command '{cmd}'. Type /help for options.[/yellow]")
            continue

        console.print()
        try:
            with active_stream.turn():
                result = state.agent(user_input)
            reply_text = str(result).strip()
            if reply_text:
                console.print()
                console.print(Markdown(reply_text))
            usage_summary = summarize_session_usage(state.trace_hook.trace_file)
            tot = usage_summary["totals"]
            state.session_tokens = int(tot["total_tokens"])
            raw_ctx = tot.get("latest_context_size")
            state.context_size = int(raw_ctx) if isinstance(raw_ctx, int) else None
            if usage_summary["turns"]:
                last = usage_summary["turns"][-1]
                ctx_part = (
                    f" · ctx: {state.context_size:,}" if state.context_size is not None else ""
                )
                console.print(
                    f"\n[dim]tokens: {last['input_tokens']:,} in · "
                    f"{last['output_tokens']:,} out · {last['total_tokens']:,} turn"
                    f"{ctx_part} (session total: {tot['total_tokens']:,})[/dim]"
                )
        except Exception as exc:
            console.print(f"\n[bold red]Error running agent:[/bold red] {exc}")


def _start_chat(*, session: str | None, no_trace_output: bool) -> None:
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    session_id = _sanitize_session_id(session) if session else _default_session_id()
    stream_handler = _RichMarkdownStreamHandler(console)

    def _make_agent(sid: str) -> tuple[Any, SimpleTraceHook]:
        return create_rehab_agent(
            settings=settings,
            db=db,
            session_id=sid,
            console=console,
            show_traces_in_cli=not no_trace_output,
            callback_handler=stream_handler,
        )

    try:
        agent, trace_hook = _make_agent(session_id)
    except ValueError as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    session_tokens, context_size = _session_token_stats(trace_hook)
    state = _SessionState(
        session_id=session_id,
        agent=agent,
        trace_hook=trace_hook,
        session_tokens=session_tokens,
        context_size=context_size,
    )

    _print_banner(console, settings, session_id)

    if sys.stdin.isatty() and sys.stdout.isatty():
        prompt_session = _create_prompt_session(settings, state)

        def _read_input() -> str:
            console.print()
            return prompt_session.prompt(FormattedText([("class:prompt", "you> ")]))
    else:

        def _read_input() -> str:
            return console.input("\n[bold green]you>[/bold green] ")

    _run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=_make_agent,
        read_input=_read_input,
        stream_handler=stream_handler,
    )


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
        _start_chat(session=session, no_trace_output=no_trace_output)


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
    _start_chat(session=session, no_trace_output=no_trace_output)


@app.command()
def context() -> None:
    """Show saved diagnoses, latest plans, and recent check-ins in SQLite."""
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    _print_context(console, db)


@app.command()
def kb(
    slug: Annotated[
        str | None,
        typer.Argument(help="Optional topic slug to read and render as Markdown."),
    ] = None,
) -> None:
    """List saved Topic Knowledge Base entries, or display a specific topic."""
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)

    if slug is None:
        _print_kb(console, topic_kb)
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
    saved = _list_saved_sessions(settings.sessions_dir)
    if saved:
        console.print("[bold]Saved sessions:[/bold] " + ", ".join(saved))
    else:
        console.print("[dim]No saved sessions yet.[/dim]")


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
    resolved = _resolve_trace_file(settings.traces_dir, session)
    if resolved is None:
        if session:
            console.print(f"[yellow]No trace file found for session '{session}'.[/yellow]")
            raise typer.Exit(code=1)
        console.print("[dim]No session trace files recorded yet.[/dim]")
        return
    sid, trace_file = resolved
    _print_usage(console, trace_file, sid)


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
    resolved = _resolve_trace_file(settings.traces_dir, session)
    if resolved is None:
        if session:
            console.print(f"[yellow]No trace file found for session '{session}'.[/yellow]")
            raise typer.Exit(code=1)
        console.print("[dim]No session trace files recorded yet.[/dim]")
        return
    _, trace_file = resolved
    _print_traces(console, trace_file)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
