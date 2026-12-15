"""Interactive chat REPL loop and slash-command dispatcher."""

from __future__ import annotations

import inspect
import shlex
import signal
import sqlite3
import sys
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Protocol, cast

from prompt_toolkit.formatted_text import FormattedText
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from strands import Agent

from rehab_agent.agent import create_rehab_agent
from rehab_agent.cli.render import (
    print_banner,
    print_channels,
    print_context,
    print_exercise_card,
    print_exercises,
    print_help,
    print_kb,
    print_kb_entry,
    print_search_results,
    print_sessions,
    print_traces,
    print_usage,
)
from rehab_agent.cli.sessions import (
    default_session_id,
    list_saved_sessions,
    sanitize_session_id,
    session_disk_fingerprint,
    validate_lookup_session_id,
)
from rehab_agent.cli.slash_helpers import allocate_new_session_id, parse_channels_add_args
from rehab_agent.cli.terminal import (
    AgentCallable,
    RichMarkdownStreamHandler,
    SessionState,
    create_prompt_session,
)
from rehab_agent.config import Settings, load_settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import SessionUsageSummary, SimpleTraceHook, summarize_session_usage

AgentFactory = Callable[[str], tuple[AgentCallable, SimpleTraceHook]]


class _CancelableAgentCallable(Protocol):
    def __call__(self, prompt: str, *, cancel_signal: threading.Event) -> object: ...


def _extract_token_stats(summary: SessionUsageSummary) -> tuple[int, int | None]:
    totals = summary["totals"]
    return totals["total_tokens"], totals["latest_context_size"]


def _session_token_stats(trace_hook: SimpleTraceHook) -> tuple[int, int | None]:
    return _extract_token_stats(summarize_session_usage(trace_hook.trace_file))


def _invoke_agent(
    agent: AgentCallable,
    user_input: str,
    *,
    cancel_signal: threading.Event,
) -> object:
    """Invoke the REPL agent, forwarding cancel_signal when supported by its signature."""
    try:
        params = inspect.signature(agent).parameters
        accepts_cancel = "cancel_signal" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_cancel = False

    if accepts_cancel:
        callable_agent = cast(_CancelableAgentCallable, agent)
        return callable_agent(user_input, cancel_signal=cancel_signal)
    return agent(user_input)


def _switch_session(
    state: SessionState,
    session_id: str,
    create_agent_for_session: AgentFactory,
    *,
    sessions_dir: Path | None = None,
) -> None:
    new_agent, new_trace_hook = create_agent_for_session(session_id)
    session_tokens, context_size = _session_token_stats(new_trace_hook)
    disk_fp = (
        session_disk_fingerprint(sessions_dir, session_id) if sessions_dir is not None else None
    )
    state.session_id = session_id
    state.agent = new_agent
    state.trace_hook = new_trace_hook
    state.session_tokens = session_tokens
    state.context_size = context_size
    state.disk_fingerprint = disk_fp


def _recreate_current_agent(
    state: SessionState,
    sessions_dir: Path,
    create_agent_for_session: AgentFactory,
    console: Console,
) -> None:
    try:
        _switch_session(
            state,
            state.session_id,
            create_agent_for_session,
            sessions_dir=sessions_dir,
        )
    except Exception as exc:
        console.print(
            f"[yellow]Warning: could not reset session state: {escape(str(exc))}[/yellow]"
        )


@contextmanager
def _scoped_turn_sigint(cancel_signal: threading.Event) -> Generator[None, None, None]:
    """Map first Ctrl+C on the main thread to cooperative cancel and second to KeyboardInterrupt."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _handle_sigint(signum: int, frame: FrameType | None) -> None:
        if not cancel_signal.is_set():
            cancel_signal.set()
            return
        raise KeyboardInterrupt

    previous_handler = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, _handle_sigint)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous_handler)


_CHANNELS_USAGE = "Usage: /channels [list | add <name> [@handle] | remove <name|@handle>]"


def _handle_channels_slash(arg: str, *, console: Console, db: RehabDatabase) -> None:
    """Dispatch /channels [list | add <name> [@handle] | remove <name|@handle>]."""
    if not arg or arg.lower() == "list":
        print_channels(console, db)
        return

    try:
        tokens = shlex.split(arg)
    except ValueError:
        tokens = arg.split()

    if not tokens:
        console.print(f"[yellow]{escape(_CHANNELS_USAGE)}[/yellow]")
        return

    action = tokens[0].lower()
    rest = tokens[1:]

    if action == "add":
        try:
            name, handle = parse_channels_add_args(rest)
            saved = db.upsert_trusted_channel(name=name, handle=handle)
        except ValueError as exc:
            console.print(f"[yellow]{escape(str(exc))}[/yellow]")
            return
        handle_str = f" ({escape(saved['handle'])})" if saved["handle"] else ""
        console.print(
            f"[green]Saved trusted channel:[/green] [bold]{escape(saved['name'])}[/bold]{handle_str}"
        )
        return

    if action in ("remove", "rm", "delete"):
        target = " ".join(rest).strip()
        if not target:
            console.print(f"[yellow]{escape('Usage: /channels remove <name|@handle>')}[/yellow]")
            return
        if db.remove_trusted_channel(target):
            console.print(f"[green]Removed trusted channel:[/green] [bold]{escape(target)}[/bold]")
        else:
            console.print(f"[yellow]Trusted channel '{escape(target)}' not found.[/yellow]")
        return

    console.print(f"[yellow]{escape(_CHANNELS_USAGE)}[/yellow]")


def _handle_slash_command(
    user_input: str,
    *,
    console: Console,
    settings: Settings,
    db: RehabDatabase,
    kb: TopicKnowledgeBase,
    state: SessionState,
    create_agent_for_session: AgentFactory,
) -> bool:
    """Execute a slash command. Returns False when the REPL should exit."""
    parts = user_input.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/quit", "/exit", "/q"):
        console.print("[dim]Goodbye![/dim]")
        return False
    if cmd == "/help":
        print_help(console)
        return True
    if cmd == "/context":
        print_context(console, db)
        return True
    if cmd == "/kb":
        if not arg:
            print_kb(console, kb)
            return True
        entry = kb.read_topic(arg)
        if entry is None:
            console.print(
                f"[yellow]Topic Knowledge Base '{escape(arg)}' not found. "
                "Use /kb to list saved topics.[/yellow]"
            )
            return True
        print_kb_entry(console, entry)
        return True
    if cmd == "/exercises":
        if not arg:
            print_exercises(console, db)
            return True
        card = db.get_exercise_card(arg)
        if card is None:
            console.print(
                f"[yellow]Exercise Card '{escape(arg)}' not found. "
                "Use /exercises to list saved cards.[/yellow]"
            )
            return True
        print_exercise_card(console, card)
        return True
    if cmd == "/search":
        if not arg:
            console.print("[yellow]Usage: /search <query>[/yellow]")
            return True
        try:
            hits = kb.search(arg)
        except ValueError as exc:
            console.print(f"[yellow]{escape(str(exc))}[/yellow]")
            return True
        print_search_results(console, arg, hits)
        return True
    if cmd == "/channels":
        _handle_channels_slash(arg, console=console, db=db)
        return True
    if cmd == "/usage":
        print_usage(console, state.trace_hook.trace_file, state.trace_hook.session_id)
        return True
    if cmd == "/traces":
        print_traces(console, state.trace_hook.trace_file)
        return True
    if cmd == "/sessions":
        print_sessions(console, settings.sessions_dir)
        return True
    if cmd == "/resume":
        sessions = list_saved_sessions(settings.sessions_dir)
        if not arg:
            if sessions:
                escaped_sessions = ", ".join(escape(s) for s in sessions)
                console.print(
                    "[yellow]Specify a session to resume (e.g. /resume "
                    f"{escape(sessions[0])}).[/yellow]\n"
                    f"[bold]Saved sessions:[/bold] {escaped_sessions}"
                )
            else:
                console.print(
                    f"[dim]{escape('No saved sessions yet. Use /new [name] to start one.')}[/dim]"
                )
            return True
        target_id = validate_lookup_session_id(arg)
        if target_id is None or target_id not in sessions:
            display_id = target_id or arg
            console.print(
                f"[yellow]Session '{escape(display_id)}' not found. "
                "Use /sessions to list saved sessions or /new to create one.[/yellow]"
            )
            return True
        _switch_session(
            state,
            target_id,
            create_agent_for_session,
            sessions_dir=settings.sessions_dir,
        )
        console.print(f"[cyan]Resumed session:[/cyan] [bold]{escape(target_id)}[/bold]")
        return True
    if cmd == "/new":
        existing_sessions = list_saved_sessions(settings.sessions_dir)
        try:
            new_id = allocate_new_session_id(arg, existing_sessions)
        except ValueError as exc:
            console.print(f"[yellow]{escape(str(exc))}[/yellow]")
            return True
        _switch_session(
            state,
            new_id,
            create_agent_for_session,
            sessions_dir=settings.sessions_dir,
        )
        console.print(f"[cyan]Started fresh session:[/cyan] [bold]{escape(new_id)}[/bold]")
        return True

    console.print(f"[yellow]Unknown command '{escape(cmd)}'. Type /help for options.[/yellow]")
    return True


def run_repl(
    *,
    console: Console,
    settings: Settings,
    db: RehabDatabase,
    kb: TopicKnowledgeBase,
    state: SessionState,
    create_agent_for_session: AgentFactory,
    read_input: Callable[[], str],
    stream_handler: RichMarkdownStreamHandler | None = None,
) -> None:
    """Run the interactive chat loop until EOF, KeyboardInterrupt, or /quit."""
    active_stream = stream_handler or RichMarkdownStreamHandler(console)
    if state.disk_fingerprint is None:
        state.disk_fingerprint = session_disk_fingerprint(settings.sessions_dir, state.session_id)
    while True:
        try:
            user_input = read_input().strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Goodbye![/dim]")
            break

        if not user_input:
            continue

        if user_input.startswith("/"):
            try:
                should_continue = _handle_slash_command(
                    user_input,
                    console=console,
                    settings=settings,
                    db=db,
                    kb=kb,
                    state=state,
                    create_agent_for_session=create_agent_for_session,
                )
            except (ValueError, OSError, UnicodeDecodeError, sqlite3.Error) as exc:
                console.print(f"[bold red]Command error:[/bold red] {escape(str(exc))}")
                continue
            if not should_continue:
                break
            continue

        current_fp = session_disk_fingerprint(settings.sessions_dir, state.session_id)
        if state.disk_fingerprint is not None and current_fp != state.disk_fingerprint:
            try:
                _switch_session(
                    state,
                    state.session_id,
                    create_agent_for_session,
                    sessions_dir=settings.sessions_dir,
                )
            except Exception as exc:
                console.print(
                    f"\n[bold red]Error reloading updated session:[/bold red] {escape(str(exc))}"
                )
                continue

        console.print()
        cancel_signal = threading.Event()
        turn_trace_hook = state.trace_hook
        prior_turn_count = len(summarize_session_usage(turn_trace_hook.trace_file)["turns"])
        turn_trace_hook.active_cancel_signal = cancel_signal
        needs_reset = False
        try:
            with _scoped_turn_sigint(cancel_signal), active_stream.turn():
                result = _invoke_agent(state.agent, user_input, cancel_signal=cancel_signal)
            if cancel_signal.is_set():
                needs_reset = True
                console.print("\n[yellow]Interrupted current turn.[/yellow]")
                continue
            reply_text = str(result).strip()
            if reply_text:
                console.print()
                console.print(Markdown(reply_text))
            usage_summary = summarize_session_usage(turn_trace_hook.trace_file)
            state.session_tokens, state.context_size = _extract_token_stats(usage_summary)
            state.disk_fingerprint = session_disk_fingerprint(
                settings.sessions_dir, state.session_id
            )
            if len(usage_summary["turns"]) > prior_turn_count:
                last = usage_summary["turns"][-1]
                ctx_part = (
                    f" · ctx: {state.context_size:,}" if state.context_size is not None else ""
                )
                console.print(
                    f"\n[dim]tokens: {last['input_tokens']:,} in · "
                    f"{last['output_tokens']:,} out · {last['total_tokens']:,} turn"
                    f"{ctx_part} (session total: {state.session_tokens:,})[/dim]"
                )
        except KeyboardInterrupt:
            cancel_signal.set()
            needs_reset = True
            console.print("\n[yellow]Interrupted current turn.[/yellow]")
        except Exception as exc:
            needs_reset = True
            console.print(f"\n[bold red]Error running agent:[/bold red] {escape(str(exc))}")
        finally:
            if turn_trace_hook.active_cancel_signal is cancel_signal:
                turn_trace_hook.active_cancel_signal = None
            if needs_reset:
                _recreate_current_agent(
                    state,
                    settings.sessions_dir,
                    create_agent_for_session,
                    console,
                )


def start_chat(*, session: str | None, no_trace_output: bool) -> None:
    """Initialize local storage, Strands agent, and prompt_toolkit REPL."""
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    session_id = sanitize_session_id(session) if session else default_session_id()
    stream_handler = RichMarkdownStreamHandler(console)

    def _make_agent(sid: str) -> tuple[Agent, SimpleTraceHook]:
        return create_rehab_agent(
            settings=settings,
            db=db,
            session_id=sid,
            console=console,
            show_traces_in_cli=not no_trace_output,
            callback_handler=stream_handler,
        )

    agent, trace_hook = _make_agent(session_id)

    session_tokens, context_size = _session_token_stats(trace_hook)
    state = SessionState(
        session_id=session_id,
        agent=agent,
        trace_hook=trace_hook,
        session_tokens=session_tokens,
        context_size=context_size,
        disk_fingerprint=session_disk_fingerprint(settings.sessions_dir, session_id),
    )

    print_banner(console, settings, session_id)

    if sys.stdin.isatty() and sys.stdout.isatty():
        prompt_session = create_prompt_session(settings, state, db=db)

        def _read_input() -> str:
            console.print()
            return prompt_session.prompt(FormattedText([("class:prompt", "you> ")]))
    else:

        def _read_input() -> str:
            return console.input("\n[bold green]you>[/bold green] ")

    run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=_make_agent,
        read_input=_read_input,
        stream_handler=stream_handler,
    )
