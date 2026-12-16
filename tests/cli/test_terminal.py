"""Tests for interactive terminal entrypoints, TTY/non-TTY fallback, and SIGINT cancellation."""

from __future__ import annotations

import json
import signal
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console

from rehab_agent.cli.repl import run_repl, start_chat
from rehab_agent.cli.terminal import (
    AgentCallable,
    RichMarkdownStreamHandler,
    SessionState,
)
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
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


def test_start_chat_tty_hydrates_tokens_renders_banner_and_uses_prompt_toolkit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """start_chat() in TTY mode hydrates session token counts, prints banner, and uses prompt_toolkit."""
    data_dir = tmp_path / "data"
    traces_dir = data_dir / "traces"
    traces_dir.mkdir(parents=True)
    trace_file = traces_dir / "trace_knee-demo.jsonl"
    trace_file.write_text(
        json.dumps(
            {
                "event": "invocation_end",
                "timestamp": "2026-01-01T10:00:00Z",
                "usage": {"input_tokens": 300, "output_tokens": 120, "total_tokens": 420},
                "context_size": 210,
                "cycles": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("REHAB_DATA_DIR", str(data_dir))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL_ID", "gemini-test-model")

    console = Console(record=True, width=120)
    monkeypatch.setattr("rehab_agent.cli.repl.Console", lambda: console)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    captured_agent_calls: list[dict[str, object]] = []

    def _fake_create_agent(
        *,
        settings: Settings,
        db: object,
        session_id: str,
        console: Console | None = None,
        show_traces_in_cli: bool = True,
        callback_handler: object = None,
    ) -> tuple[object, SimpleTraceHook]:
        captured_agent_calls.append(
            {
                "session_id": session_id,
                "show_traces_in_cli": show_traces_in_cli,
                "callback_handler": callback_handler,
            }
        )
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            console=console,
            show_in_cli=show_traces_in_cli,
        )
        return (lambda prompt: f"reply:{prompt}"), hook

    monkeypatch.setattr("rehab_agent.cli.repl.create_rehab_agent", _fake_create_agent)

    prompt_inputs = iter(["/help", "/quit"])
    captured_state: list[SessionState] = []

    class _FakePromptSession:
        def prompt(self, _message: object) -> str:
            return next(prompt_inputs)

    def _fake_create_prompt_session(
        _settings: Settings,
        state: SessionState,
        *,
        db: object = None,
    ) -> _FakePromptSession:
        captured_state.append(state)
        return _FakePromptSession()

    monkeypatch.setattr(
        "rehab_agent.cli.repl.create_prompt_session",
        _fake_create_prompt_session,
    )

    start_chat(session="knee demo!", no_trace_output=True)

    assert len(captured_agent_calls) == 1
    assert captured_agent_calls[0]["session_id"] == "knee-demo"
    assert captured_agent_calls[0]["show_traces_in_cli"] is False
    assert isinstance(captured_agent_calls[0]["callback_handler"], RichMarkdownStreamHandler)

    assert len(captured_state) == 1
    assert captured_state[0].session_id == "knee-demo"
    assert captured_state[0].session_tokens == 420
    assert captured_state[0].context_size == 210

    output = console.export_text()
    assert "Rehab Agent" in output
    assert "gemini-test-model" in output
    assert "knee-demo" in output
    assert "CLI Commands" in output
    assert "Goodbye!" in output


def test_start_chat_non_tty_falls_back_to_console_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """start_chat() in non-TTY mode skips prompt_toolkit and reads via Console.input."""
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    console = Console(record=True, width=120)
    inputs = iter(["hello physio", "/quit"])
    input_prompts: list[str] = []

    def _fake_input(prompt: str = "") -> str:
        input_prompts.append(prompt)
        return next(inputs)

    monkeypatch.setattr(console, "input", _fake_input)
    monkeypatch.setattr("rehab_agent.cli.repl.Console", lambda: console)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)

    def _forbid_prompt_session(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("create_prompt_session should not be called in non-TTY mode")

    monkeypatch.setattr("rehab_agent.cli.repl.create_prompt_session", _forbid_prompt_session)

    def _fake_create_agent(
        *,
        settings: Settings,
        db: object,
        session_id: str,
        console: Console | None = None,
        show_traces_in_cli: bool = True,
        callback_handler: object = None,
    ) -> tuple[object, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            console=console,
            show_in_cli=show_traces_in_cli,
        )
        return (lambda prompt: f"Mocked answer to {prompt}"), hook

    monkeypatch.setattr("rehab_agent.cli.repl.create_rehab_agent", _fake_create_agent)

    start_chat(session=None, no_trace_output=False)

    assert len(input_prompts) == 2
    output = console.export_text()
    assert "Rehab Agent" in output
    assert "Mocked answer to hello physio" in output
    assert "Goodbye!" in output
