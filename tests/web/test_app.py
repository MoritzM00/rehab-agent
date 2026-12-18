"""Tests for FastAPI endpoints, session management, static assets, and Uvicorn launcher."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.app import create_web_app
from rehab_agent.web.server import start_web_server
from rehab_agent.web.sessions import (
    DEFAULT_AGENT_ID,
    WebSessionRuntime,
    validate_session_id,
)


def test_validate_session_id() -> None:
    assert validate_session_id("shoulder-rehab_1") == "shoulder-rehab_1"
    with pytest.raises(ValueError):
        validate_session_id("../escape")
    with pytest.raises(ValueError):
        validate_session_id("has space")
    with pytest.raises(ValueError):
        validate_session_id("")


def test_static_assets_health_and_security_headers(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    db = RehabDatabase(settings.db_path)

    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!DOCTYPE html><html><head><title>Rehab Agent</title>"
        '<script type="module" src="/static/assets/index-abc.js"></script>'
        '<link rel="stylesheet" href="/static/assets/index-abc.css" />'
        '</head><body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    (assets_dir / "index-abc.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "index-abc.css").write_text("body { margin: 0; }", encoding="utf-8")
    (dist_dir / "logo-light.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (dist_dir / "logo-dark.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    app = create_web_app(settings=settings, db=db, static_dir=dist_dir)
    client = TestClient(app)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "Rehab Agent" in index_resp.text
    assert "no-store" in index_resp.headers["cache-control"].lower()
    assert "default-src 'self'" in index_resp.headers["content-security-policy"]
    assert index_resp.headers["x-content-type-options"] == "nosniff"
    assert index_resp.headers["x-frame-options"] == "DENY"
    assert index_resp.headers["referrer-policy"] == "no-referrer"

    referenced_assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', index_resp.text)
    assert any(path.endswith(".js") for path in referenced_assets)
    assert any(path.endswith(".css") for path in referenced_assets)

    for asset in (
        *referenced_assets,
        "/static/logo-light.png",
        "/static/logo-dark.png",
    ):
        resp = client.get(asset)
        assert resp.status_code == 200, f"Expected 200 for {asset}, got {resp.status_code}"

    # Unbuilt frontend directory surfaces an actionable 503 error.
    missing_client = TestClient(
        create_web_app(settings=settings, db=db, static_dir=tmp_path / "missing-dist")
    )
    missing_resp = missing_client.get("/")
    assert missing_resp.status_code == 503
    assert "make web-build" in missing_resp.json()["detail"]

    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    assert health_resp.headers["cache-control"] == "no-store"
    assert health_resp.json() == {
        "status": "ok",
        "model_id": "gemini-test-model",
        "api_key_configured": True,
    }


def test_session_endpoints_and_validation(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
    seed_strands_session: Callable[[Path, Path, str], None],
) -> None:
    settings = make_web_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    seed_strands_session(settings.sessions_dir, settings.traces_dir, "knee-rehab")

    client = TestClient(create_web_app(settings=settings, db=db))

    list_resp = client.get("/api/sessions")
    assert list_resp.status_code == 200
    sessions = list_resp.json()["sessions"]
    assert [s["session_id"] for s in sessions] == ["knee-rehab"]

    create_resp = client.post("/api/sessions", json={"session_id": "Left Ankle! "})
    assert create_resp.status_code == 200
    assert create_resp.json() == {"session_id": "Left-Ankle"}

    default_resp = client.post("/api/sessions", json={})
    assert default_resp.status_code == 200
    assert default_resp.json()["session_id"].startswith("session-")

    msgs_resp = client.get("/api/sessions/knee-rehab/messages")
    assert msgs_resp.status_code == 200
    payload = msgs_resp.json()
    assert payload["session_id"] == "knee-rehab"
    assert len(payload["messages"]) == 2
    assert payload["usage"]["totals"]["total_tokens"] == 520

    empty_resp = client.get("/api/sessions/brand-new/messages")
    assert empty_resp.status_code == 200
    assert empty_resp.json()["messages"] == []
    assert not (settings.sessions_dir / "session_brand-new").exists()

    bad_resp = client.get("/api/sessions/bad%20name/messages")
    assert bad_resp.status_code == 400


def test_chat_returns_503_when_api_key_missing(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path, api_key="")
    db = RehabDatabase(settings.db_path)
    client = TestClient(create_web_app(settings=settings, db=db))

    resp = client.post("/api/sessions/s1/chat", json={"message": "hello"})
    assert resp.status_code == 503
    assert "GEMINI_API_KEY" in resp.json()["detail"]


def test_web_session_runtime_reloads_when_cli_updates_disk(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
) -> None:
    settings = make_web_settings(tmp_path)
    created: list[int] = []

    class DummyAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            yield {"data": "ok"}

    def factory(session_id: str) -> tuple[DummyAgent, SimpleTraceHook]:
        created.append(len(created) + 1)
        return DummyAgent(), SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )

    runtime = WebSessionRuntime(sessions_dir=settings.sessions_dir, agent_factory=factory)
    a1, _ = runtime.get_or_create("sync-test")
    a2, _ = runtime.get_or_create("sync-test")
    assert a1 is a2
    assert len(created) == 1

    # Simulate the CLI writing a message file into the same session directory.
    msg_dir = (
        settings.sessions_dir
        / "session_sync-test"
        / "agents"
        / f"agent_{DEFAULT_AGENT_ID}"
        / "messages"
    )
    msg_dir.mkdir(parents=True)
    time.sleep(0.02)
    (msg_dir / "message_0.json").write_text("{}", encoding="utf-8")

    a3, _ = runtime.get_or_create("sync-test")
    assert a3 is not a1
    assert len(created) == 2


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


def test_corrupt_session_json_does_not_crash_session_listing(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)

    bad_dir = settings.sessions_dir / "session_broken-s1"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "session.json").write_text("{corrupt-json", encoding="utf-8")

    app = create_web_app(settings=settings, db=db)
    client = TestClient(app)

    resp = client.get("/api/sessions")
    assert resp.status_code == 200
    assert any(s["session_id"] == "broken-s1" for s in resp.json()["sessions"])

    msgs = client.get("/api/sessions/broken-s1/messages")
    assert msgs.status_code == 200
    assert msgs.json()["messages"] == []
