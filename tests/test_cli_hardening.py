"""Offline tests for CLI REPL interrupt handling, Rich escaping, sessions, and streaming."""

from __future__ import annotations

import json
import signal
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console
from typer.testing import CliRunner

from rehab_agent.cli import app as cli_app
from rehab_agent.cli import commands
from rehab_agent.cli.render import (
    print_channels,
    print_context,
    print_exercise_card,
    print_kb,
    print_search_results,
    print_traces,
)
from rehab_agent.cli.repl import run_repl
from rehab_agent.cli.sessions import (
    list_saved_sessions,
    resolve_trace_file,
    sanitize_session_id,
)
from rehab_agent.cli.terminal import (
    AgentCallable,
    RichMarkdownStreamHandler,
    SessionState,
    SlashCommandCompleter,
)
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KnowledgeSearchHit
from rehab_agent.tracing import SimpleTraceHook, read_trace_events


def _make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    return settings


def test_cli_repl_keyboard_interrupt_resilience_and_markup_escaping(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    (settings.sessions_dir / "session_existing").mkdir()
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    console = Console(record=True, force_terminal=False)

    observed_signals: list[threading.Event] = []

    def fake_agent(prompt: str, *, cancel_signal: threading.Event | None = None) -> str:
        assert cancel_signal is not None
        observed_signals.append(cancel_signal)
        if prompt == "interrupt-me":
            raise KeyboardInterrupt
        if prompt == "markup-err":
            raise RuntimeError("broken [/bold] [invalid] error")
        return "Recovered cleanly."

    created_hooks: list[SimpleTraceHook] = []

    def factory(session_id: str) -> tuple[AgentCallable, SimpleTraceHook]:
        if session_id == "bad-switch":
            raise OSError("disk full [/foo]")
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            console=console,
            show_in_cli=True,
        )
        created_hooks.append(hook)
        return fake_agent, hook

    init_agent, init_hook = factory("init")
    state = SessionState(session_id="init", agent=init_agent, trace_hook=init_hook)

    inputs = iter(
        [
            "interrupt-me",
            "after interrupt",
            "markup-err",
            "/channels add @HandleOnly",
            "/new existing",
            "/new bad-switch",
            "/kb [/broken]",
            "/exercises [/broken]",
            "/bogus[/tag]",
            "/quit",
        ]
    )

    run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=factory,
        read_input=lambda: next(inputs),
    )

    out = console.export_text()
    assert "Interrupted current turn." in out
    assert observed_signals[0].is_set()
    assert state.trace_hook.active_cancel_signal is None
    assert "Recovered cleanly." in out
    assert "broken [/bold] [invalid] error" in out
    assert "Please provide a channel name before the @handle" in out
    assert "[@handle]" in out
    assert "Session 'existing' already exists" in out
    assert "Command error: disk full [/foo]" in out
    # Interrupted/failed turns recreate agent state (initial + interrupt + markup-err = 3 hooks).
    assert len(created_hooks) == 3
    assert state.trace_hook is not init_hook
    # Failed _switch_session (/new bad-switch) must not mutate session state.
    assert state.session_id == "init"
    assert state.agent is fake_agent
    assert state.trace_hook is created_hooks[-1]


def test_cli_render_escaping_sessions_commands_and_stream_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    console = Console(record=True, force_terminal=False)

    # Seed records containing Rich-breaking bracket syntax like [/foo].
    db.upsert_condition(
        diagnosis="Tendinopathy [/bold]",
        body_area="shoulder [red]",
        side="left",
        doctor_precautions="No [/green] load",
    )
    db.upsert_trusted_channel(name="Channel [/cyan]", handle="@ChanHandle", focus="Focus [/dim]")
    card = db.upsert_exercise_card(
        name="Press [/bold]",
        body_area="shoulder",
        why_it_helps="Helps [/yellow] tissue",
        cues=["Cue [/red]"],
        precautions="Stop if [/cyan] sharp",
    )
    print_context(console, db)
    print_kb(console, kb)
    print_exercise_card(console, card)
    print_channels(console, db)
    hits: list[KnowledgeSearchHit] = [
        {
            "entity_type": "exercise",
            "entity_id": "press",
            "title": "Press [/bold]",
            "snippet": "Snippet [/red] text",
            "score": 1.0,
            "metadata": {"body_area": "shoulder", "demo_videos": []},
        }
    ]
    print_search_results(console, "[/query]", hits)
    trace_file = settings.traces_dir / "trace_s1.jsonl"
    trace_file.write_text(
        json.dumps(
            {
                "timestamp": "2026-01-01T12:00:00+00:00",
                "event": "tool_end",
                "tool_name": "tool[/bold]",
                "status": "error",
                "error": "boom [/red]",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    print_traces(console, trace_file)
    assert "Tendinopathy [/bold]" in console.export_text()

    # Session ID contract alignment (120-char cap, valid session_* only, empty resolve fallback).
    long_id = sanitize_session_id("a" * 200)
    assert len(long_id) == 120
    (settings.sessions_dir / "session_Alpha-1").mkdir()
    (settings.sessions_dir / "random-dir").mkdir()
    (settings.sessions_dir / ".hidden").mkdir()
    (settings.sessions_dir / "session_").mkdir()
    assert list_saved_sessions(settings.sessions_dir) == ["Alpha-1"]
    resolved_empty = resolve_trace_file(settings.traces_dir, "   ")
    assert resolved_empty is not None and resolved_empty[0] == "s1"

    # Case-insensitive /resume completion and resilient completer on DB errors.
    class BrokenDB:
        def list_exercise_cards(self) -> list[dict[str, object]]:
            raise sqlite3.OperationalError("locked")

    completer = SlashCommandCompleter(
        settings.sessions_dir, settings.kb_dir, db=cast(Any, BrokenDB())
    )
    resume_matches = [
        c.text for c in completer.get_completions(Document("/resume al"), CompleteEvent())
    ]
    assert resume_matches == ["Alpha-1"]
    assert list(completer.get_completions(Document("/exercises "), CompleteEvent())) == []

    # RichMarkdownStreamHandler handles None-valued keys and throttles Live.update.
    stream_console = Console(record=True, force_terminal=False)
    handler = RichMarkdownStreamHandler(stream_console, update_interval_seconds=0.5)
    update_count = 0
    with handler.turn():
        assert handler._live is not None
        orig_update = handler._live.update

        def _counting_update(*args: Any, **kwargs: Any) -> None:
            nonlocal update_count
            update_count += 1
            orig_update(*args, **kwargs)

        monkeypatch.setattr(handler._live, "update", _counting_update)
        handler(event={"contentBlockStart": None})
        handler(event={"contentBlockStart": {"start": None}})
        for i in range(10):
            handler(data=f"tok{i} ")
        # First token renders; remaining 9 within 0.5s are throttled.
        assert update_count == 1
        handler(complete=True)
        assert update_count == 2

    # CLI _root rejects --session placed before subcommand, and reset handles RuntimeError cleanly.
    runner = CliRunner()
    bad_order = runner.invoke(cli_app, ["--session", "foo", "sessions"])
    assert bad_order.exit_code == 2
    assert "after the subcommand" in bad_order.output

    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        commands,
        "inspect_reset_scope",
        lambda _s: (_ for _ in ()).throw(RuntimeError("Database is locked [/bold]")),
    )
    reset_err = runner.invoke(cli_app, ["reset", "--yes"])
    assert reset_err.exit_code == 1
    assert "Database is locked [/bold]" in reset_err.output


def test_cli_repl_sigint_cancellation_recreation_disk_sync_and_token_footer(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    console = Console(record=True, force_terminal=False)
    prev_handler = signal.getsignal(signal.SIGINT)

    factory_calls: list[str] = []

    def factory(session_id: str) -> tuple[AgentCallable, SimpleTraceHook]:
        factory_calls.append(session_id)
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            console=console,
            show_in_cli=True,
        )

        def fake_agent(prompt: str, *, cancel_signal: threading.Event | None = None) -> str:
            assert cancel_signal is not None
            if prompt == "soft-sigint":
                # First SIGINT sets cancel_signal without raising KeyboardInterrupt.
                signal.raise_signal(signal.SIGINT)
                assert cancel_signal.is_set()
                # Late tool events while cancelled must be suppressed from CLI console.
                hook.on_before_tool(
                    cast(
                        Any,
                        SimpleNamespace(
                            tool_use={"name": "late_tool", "input": {}, "toolUseId": "t1"}
                        ),
                    )
                )
                hook.on_after_tool(
                    cast(
                        Any,
                        SimpleNamespace(
                            tool_use={"name": "late_tool", "toolUseId": "t1"},
                            duration=0.1,
                            result={"status": "ok", "content": [{"text": "done"}]},
                            exception=None,
                        ),
                    )
                )
                return "should not print"
            if prompt == "double-sigint":
                signal.raise_signal(signal.SIGINT)
                assert cancel_signal.is_set()
                # Second SIGINT force-raises KeyboardInterrupt.
                signal.raise_signal(signal.SIGINT)
                return "unreachable"
            if prompt == "with-usage":
                metrics = SimpleNamespace(
                    latest_agent_invocation=SimpleNamespace(
                        usage={
                            "inputTokens": 111,
                            "outputTokens": 22,
                            "totalTokens": 133,
                            "cacheReadInputTokens": 0,
                        },
                        cycles=[SimpleNamespace()],
                    ),
                    latest_context_size=111,
                )
                hook.on_after_invocation(
                    cast(
                        Any,
                        SimpleNamespace(
                            result=SimpleNamespace(stop_reason="end_turn", metrics=metrics)
                        ),
                    )
                )
                return "Turn with usage."
            return f"Reply: {prompt}"

        return fake_agent, hook

    init_agent, init_hook = factory("sync-session")
    state = SessionState(session_id="sync-session", agent=init_agent, trace_hook=init_hook)

    # Simulate an external Web UI write between turns.
    messages_dir = (
        settings.sessions_dir / "session_sync-session" / "agents" / "agent_rehab_agent" / "messages"
    )

    turn_sequence = [
        "with-usage",
        "no-usage-turn",
        "soft-sigint",
        "double-sigint",
        "after-external-web-write",
        "/quit",
    ]
    turn_idx = 0

    def _next_input() -> str:
        nonlocal turn_idx
        val = turn_sequence[turn_idx]
        if val == "after-external-web-write":
            messages_dir.mkdir(parents=True, exist_ok=True)
            (messages_dir / "message_0.json").write_text('{"role":"user"}', encoding="utf-8")
        turn_idx += 1
        return val

    run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=factory,
        read_input=_next_input,
    )

    assert signal.getsignal(signal.SIGINT) is prev_handler
    out = console.export_text()
    assert out.count("Interrupted current turn.") == 2
    assert "should not print" not in out
    assert "late_tool" not in out
    # Token footer printed once for "with-usage", NOT reprinted on "no-usage-turn".
    assert out.count("tokens: 111 in") == 1
    assert "Reply: after-external-web-write" in out
    # Initial + soft-sigint reset + double-sigint reset + external disk sync reload = 4.
    assert len(factory_calls) == 4

    # read_trace_events ignores valid non-dict JSON lines.
    bad_trace = settings.traces_dir / "trace_non_dict.jsonl"
    bad_trace.write_text('123\n"str"\n["list"]\nnull\n{"event":"ok"}\n', encoding="utf-8")
    assert read_trace_events(bad_trace, limit=None) == [{"event": "ok"}]
