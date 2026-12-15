"""Offline unit and API tests for the FastAPI local web chat interface."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from rehab_agent.cli import app as cli_app
from rehab_agent.cli import commands
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.app import create_web_app
from rehab_agent.web.server import build_web_url, is_loopback_host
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
    app = create_web_app(settings=settings, db=db)
    client = TestClient(app)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "Rehab Agent" in index_resp.text
    assert "default-src 'self'" in index_resp.headers["content-security-policy"]
    assert index_resp.headers["x-content-type-options"] == "nosniff"
    assert index_resp.headers["x-frame-options"] == "DENY"
    assert index_resp.headers["referrer-policy"] == "no-referrer"

    for asset in (
        "/static/app.js",
        "/static/markdown.js",
        "/static/styles.css",
        "/static/logo-light.png",
        "/static/logo-dark.png",
    ):
        resp = client.get(asset)
        assert resp.status_code == 200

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


def test_trace_hook_listener_errors_do_not_break_tracing(tmp_path: Path) -> None:
    def broken_listener(payload: dict[str, object]) -> None:
        raise RuntimeError("UI closed")

    hook = SimpleTraceHook(
        session_id="resilient",
        traces_dir=tmp_path,
        show_in_cli=False,
        event_listener=broken_listener,
    )
    hook.on_before_invocation(cast(Any, SimpleNamespace()))
    assert hook.trace_file.exists()
    assert "invocation_start" in hook.trace_file.read_text(encoding="utf-8")


def test_web_cli_subcommand_and_url_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("0.0.0.0") is False

    assert build_web_url("127.0.0.1", 8000) == "http://127.0.0.1:8000/"
    assert (
        build_web_url("127.0.0.1", 8080, session="shoulder rehab")
        == "http://127.0.0.1:8080/?session=shoulder-rehab"
    )
    assert build_web_url("::1", 8000) == "http://[::1]:8000/"

    captured: dict[str, Any] = {}

    def fake_start_web(
        *,
        host: str,
        port: int,
        session: str | None,
        open_browser: bool,
    ) -> None:
        captured.update(
            {
                "host": host,
                "port": port,
                "session": session,
                "open_browser": open_browser,
            }
        )

    monkeypatch.setattr(commands, "start_web", fake_start_web)
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        ["web", "--host", "127.0.0.1", "--port", "9001", "--session", "my-knee", "--no-open"],
    )
    assert result.exit_code == 0, result.output
    assert captured == {
        "host": "127.0.0.1",
        "port": 9001,
        "session": "my-knee",
        "open_browser": False,
    }


def test_web_markdown_renders_nested_and_loose_ordered_lists() -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        if os.getenv("CI"):
            pytest.fail("Node.js is required in CI for XSS/Markdown tests")
        pytest.skip("Node.js not available in test environment")

    markdown_js = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "rehab_agent"
        / "web"
        / "static"
        / "markdown.js"
    )
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

// Ordered list with nested bullet points stays a single <ol> with nested <ul>s.
const nestedMd = [
  "1. **Stage 1: Isometrics**",
  "   - Used for pain relief.",
  "   - Holds at ~60 deg.",
  "2. **Stage 2: HSR**",
  "   - Progressive heavy slow loading.",
  "3. **Stage 3: Plyometrics**",
  "   - Energy storage drills.",
].join("\\n");
const nestedHtml = renderMarkdown(nestedMd);
assert.equal((nestedHtml.match(/<ol\\b/g) || []).length, 1);
assert.equal((nestedHtml.match(/<ul>/g) || []).length, 3);
assert.ok(nestedHtml.includes("<strong>Stage 1: Isometrics</strong><ul><li>Used for pain relief.</li>"));
assert.ok(nestedHtml.includes("<strong>Stage 2: HSR</strong><ul><li>Progressive heavy slow loading.</li>"));

// Loose ordered list with blank lines stays a single <ol>.
const looseHtml = renderMarkdown("1. First\\n\\n2. Second\\n\\n3. Third");
assert.equal(looseHtml, "<ol><li>First</li><li>Second</li><li>Third</li></ol>");

// Explicit non-1 start preserves start attribute.
const startHtml = renderMarkdown("3. Third\\n4. Fourth");
assert.equal(startHtml, '<ol start="3"><li>Third</li><li>Fourth</li></ol>');

// Deep 3-level nesting works cleanly.
const deepHtml = renderMarkdown("1. Outer\\n   - Mid\\n     1. Inner A\\n     2. Inner B\\n2. Outer 2");
assert.equal(
  deepHtml,
  "<ol><li>Outer<ul><li>Mid<ol><li>Inner A</li><li>Inner B</li></ol></li></ul></li><li>Outer 2</li></ol>"
);
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script, str(markdown_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node markdown test failed:\n{proc.stderr}\n{proc.stdout}"
