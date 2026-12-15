"""Offline tests for CLI/Web entrypoints, Rich rendering helpers, and test isolation."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from rehab_agent.cli.render import print_banner, print_search_results
from rehab_agent.cli.repl import start_chat
from rehab_agent.cli.terminal import RichMarkdownStreamHandler, SessionState
from rehab_agent.config import Settings, load_settings
from rehab_agent.storage.models import KnowledgeSearchHit
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.server import start_web_server


def test_conftest_isolates_env_while_allowing_explicit_env_path(tmp_path: Path) -> None:
    """Default load_settings() ignores developer .env, while explicit env_path still loads."""
    default_settings = load_settings()
    assert default_settings.gemini_api_key == ""

    env_file = tmp_path / "custom.env"
    env_file.write_text(
        f"GEMINI_API_KEY=explicit-test-key\nREHAB_DATA_DIR={tmp_path / 'data'}\n",
        encoding="utf-8",
    )
    loaded = load_settings(env_path=env_file)
    assert loaded.gemini_api_key == "explicit-test-key"
    assert loaded.data_dir == (tmp_path / "data").resolve()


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


def test_start_web_server_banner_escaping_warnings_and_timer_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """start_web_server() renders escaped banner, warnings, runs uvicorn, and cancels timer."""
    weird_dir = tmp_path / "d_[red]x[/red]"
    monkeypatch.setenv("REHAB_DATA_DIR", str(weird_dir))

    timers: list[SimpleNamespace] = []

    class _FakeTimer:
        def __init__(self, delay: float, func: object, args: tuple[object, ...] = ()) -> None:
            self.record = SimpleNamespace(
                delay=delay,
                func=func,
                args=args,
                daemon=False,
                started=False,
                cancelled=False,
            )
            timers.append(self.record)

        @property
        def daemon(self) -> bool:
            return bool(self.record.daemon)

        @daemon.setter
        def daemon(self, value: bool) -> None:
            self.record.daemon = value

        def start(self) -> None:
            self.record.started = True

        def cancel(self) -> None:
            self.record.cancelled = True

    monkeypatch.setattr("rehab_agent.web.server.threading.Timer", _FakeTimer)

    uvicorn_calls: list[dict[str, object]] = []

    def _fake_uvicorn_run(app: object, *, host: str, port: int, log_level: str) -> None:
        uvicorn_calls.append({"app": app, "host": host, "port": port, "log_level": log_level})

    monkeypatch.setattr("rehab_agent.web.server.uvicorn.run", _fake_uvicorn_run)

    # 1. Loopback + missing API key + markup brackets in data_dir + open_browser=True
    console_loopback = Console(record=True, width=220)
    monkeypatch.setattr("rehab_agent.web.server.Console", lambda: console_loopback)

    start_web_server(host="127.0.0.1", port=8765, session="knee plan", open_browser=True)

    loopback_out = console_loopback.export_text()
    assert "http://127.0.0.1:8765/?session=knee-plan" in loopback_out
    assert "d_[red]x[/red]" in loopback_out
    assert "GEMINI_API_KEY is not set" in loopback_out
    assert "Security warning:" not in loopback_out
    assert len(uvicorn_calls) == 1
    assert uvicorn_calls[0]["host"] == "127.0.0.1"
    assert uvicorn_calls[0]["port"] == 8765
    assert len(timers) == 1
    assert timers[0].daemon is True
    assert timers[0].started is True
    assert timers[0].cancelled is True
    assert timers[0].args == ("http://127.0.0.1:8765/?session=knee-plan",)

    # 2. Non-loopback host with Rich markup + uvicorn startup failure still cancels timer
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    console_exposed = Console(record=True, width=160)
    monkeypatch.setattr("rehab_agent.web.server.Console", lambda: console_exposed)

    def _failing_uvicorn_run(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("address already in use")

    monkeypatch.setattr("rehab_agent.web.server.uvicorn.run", _failing_uvicorn_run)

    with pytest.raises(RuntimeError, match="address already in use"):
        start_web_server(host="[red]0.0.0.0[/red]", port=8000, session=None, open_browser=True)

    exposed_out = console_exposed.export_text()
    assert "Security warning:" in exposed_out
    assert "[red]0.0.0.0[/red]" in exposed_out
    assert "GEMINI_API_KEY is not set" not in exposed_out
    assert len(timers) == 2
    assert timers[1].started is True
    assert timers[1].cancelled is True

    # 3. open_browser=False does not create any timer
    monkeypatch.setattr("rehab_agent.web.server.uvicorn.run", _fake_uvicorn_run)
    start_web_server(host="127.0.0.1", port=8001, open_browser=False)
    assert len(timers) == 2


def test_print_banner_and_print_search_results_all_entity_types(tmp_path: Path) -> None:
    """print_banner() and print_search_results() render and escape topic, exercise, video, and paper hits."""
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-[bold]3.8[/bold]-flash",
        data_dir=tmp_path / "dir_[cyan]x[/cyan]",
    )
    banner_console = Console(record=True, width=160)
    print_banner(banner_console, settings, session_id="sess_[red]1[/red]")
    banner_text = banner_console.export_text()
    assert "Rehab Agent" in banner_text
    assert "gemini-[bold]3.8[/bold]-flash" in banner_text
    assert "sess_[red]1[/red]" in banner_text
    assert "dir_[cyan]x[/cyan]" in banner_text
    assert "not a diagnostic tool" in banner_text

    # Empty search results
    empty_console = Console(record=True, width=160)
    print_search_results(empty_console, "[red]none[/red]", [], scope="videos")
    empty_text = empty_console.export_text()
    assert "No local knowledge matches for '[red]none[/red]' (scope=videos)." in empty_text

    # Rich hits across all four entity types: topic, exercise, video (trusted + chapters), paper
    hits: list[KnowledgeSearchHit] = [
        {
            "entity_type": "topic",
            "entity_id": "patellar-tendinopathy",
            "title": "Patellar Tendinopathy",
            "snippet": "Heavy slow resistance loading protocol.",
            "score": -1.5,
            "metadata": {
                "slug": "patellar-tendinopathy",
                "is_stale": False,
                "evidence_tier": "systematic_review",
            },
        },
        {
            "entity_type": "exercise",
            "entity_id": "spanish-squat",
            "title": "Spanish Squat",
            "snippet": "Isometric quad hold with rigid strap.",
            "score": -1.2,
            "metadata": {
                "slug": "spanish-squat",
                "body_area": "knee",
                "demo_videos": [{"video_id": "abc12345678"}],
            },
        },
        {
            "entity_type": "video",
            "entity_id": "dQw4w9WgXcQ",
            "title": "Patellar Rehab [bold]Guide[/bold]",
            "snippet": "Step-by-step decline squat cues.",
            "score": -1.0,
            "metadata": {
                "citation": "YT:dQw4w9WgXcQ",
                "channel_title": "E3 Rehab",
                "is_trusted_channel": True,
                "matching_chapters": [
                    {"time": "03:15", "seconds": 195, "title": "Spanish Squat Setup"},
                ],
            },
        },
        {
            "entity_type": "paper",
            "entity_id": "PMID:35123456",
            "title": "Heavy Slow Resistance vs Eccentric Training",
            "snippet": "12-week RCT showing equivalent VISA-P gains.",
            "score": -0.8,
            "metadata": {
                "citation": "PMID:35123456",
                "pub_year": "2022",
            },
        },
    ]

    results_console = Console(record=True, width=200)
    print_search_results(results_console, "patellar squat", hits, scope="all")
    results_text = results_console.export_text()
    assert "Local Knowledge Search: 'patellar squat' (scope=all)" in results_text
    assert "fresh · systematic_review" in results_text
    assert "knee · 1 video(s)" in results_text
    assert "YT:dQw4w9WgXcQ" in results_text
    assert "Patellar Rehab [bold]Guide[/bold]" in results_text
    assert "E3 Rehab · Trusted | ch 03:15 Spanish Squat Setup" in results_text
    assert "PMID:35123456" in results_text
    assert "PMID:35123456 2022" in results_text
