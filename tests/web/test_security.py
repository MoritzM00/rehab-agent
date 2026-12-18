"""Offline security tests for local Web UI host, origin, CSP, and cache headers."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.app import create_web_app
from rehab_agent.web.security import LAN_HOST_SENTINEL
from rehab_agent.web.server import allowed_hosts_for_bind, is_loopback_host


def test_web_dns_rebinding_origin_csp_and_sse_no_store(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)

    class SimpleAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            yield {"data": "hello"}

    def fake_factory(session_id: str) -> tuple[SimpleAgent, SimpleTraceHook]:
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            show_in_cli=False,
        )
        return SimpleAgent(), hook

    assert allowed_hosts_for_bind("127.0.0.1") == ("127.0.0.1", "localhost", "::1")
    assert allowed_hosts_for_bind("0.0.0.0") == ("127.0.0.1", "localhost", "::1", LAN_HOST_SENTINEL)
    assert "192.168.1.5" in allowed_hosts_for_bind("192.168.1.5")

    lan_app = create_web_app(
        settings=settings,
        db=db,
        agent_factory=fake_factory,
        allowed_hosts=allowed_hosts_for_bind("0.0.0.0"),
    )
    lan_client = TestClient(lan_app, base_url="http://192.168.1.5:8000")
    assert lan_client.get("/api/health", headers={"Host": "192.168.1.5:8000"}).status_code == 200
    assert lan_client.get("/api/health", headers={"Host": "rehab.local:8000"}).status_code == 200
    assert (
        lan_client.get("/api/health", headers={"Host": "attacker.example:8000"}).status_code == 403
    )

    app = create_web_app(
        settings=settings,
        db=db,
        agent_factory=fake_factory,
        allowed_hosts=("127.0.0.1", "localhost", "::1"),
    )
    client = TestClient(app, base_url="http://127.0.0.1:8000")

    # DNS rebinding attempt with foreign Host header is blocked.
    rebinding = client.get("/api/health", headers={"Host": "attacker.example:8000"})
    assert rebinding.status_code == 403

    # Cross-site and cross-origin API requests are blocked.
    cross_site = client.get("/api/health", headers={"Sec-Fetch-Site": "cross-site"})
    assert cross_site.status_code == 403

    cross_origin = client.post(
        "/api/sessions/s1/command",
        json={"command": "/kb"},
        headers={"Origin": "http://evil.example:8000"},
    )
    assert cross_origin.status_code == 403

    wrong_port_origin = client.post(
        "/api/sessions/s1/command",
        json={"command": "/kb"},
        headers={"Origin": "http://127.0.0.1:9999"},
    )
    assert wrong_port_origin.status_code == 403

    # Same-origin local request succeeds with hardened CSP and no path leak in /kb.
    kb_resp = client.post(
        "/api/sessions/s1/command",
        json={"command": "/kb"},
        headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
    )
    assert kb_resp.status_code == 200
    assert str(settings.kb_dir) not in kb_resp.json()["markdown"]
    csp = kb_resp.headers["content-security-policy"]
    assert "base-uri 'none'" in csp
    assert "form-action 'none'" in csp

    # SSE chat response sends Cache-Control: no-cache, no-store.
    chat_resp = client.post(
        "/api/sessions/s1/chat",
        json={"message": "hi"},
        headers={"Origin": "http://127.0.0.1:8000"},
    )
    assert chat_resp.status_code == 200
    assert "no-store" in chat_resp.headers["cache-control"].lower()
    assert "no-cache" in chat_resp.headers["cache-control"].lower()

    # Agent initialization 500 does not leak raw internal exception details.
    def broken_factory(session_id: str) -> tuple[SimpleAgent, SimpleTraceHook]:
        raise RuntimeError("/Users/secret/path/internal.db failed")

    broken_client = TestClient(
        create_web_app(settings=settings, db=db, agent_factory=broken_factory)
    )
    init_err = broken_client.post("/api/sessions/s1/chat", json={"message": "hi"})
    assert init_err.status_code == 500
    assert "/Users/secret" not in init_err.json()["detail"]

    # Hardened middleware: malformed IPv6, userinfo/path host tricks, same-site, 403 headers, CSP.
    assert is_loopback_host("[::1]") is True
    assert "img-src 'self';" in csp
    assert "img-src 'self' data:" not in csp

    for bad_headers in (
        {"Host": "[::1"},
        {"Host": "evil.com@127.0.0.1:8000"},
        {"Host": "127.0.0.1/evil"},
        {"Origin": "http://[::1"},
        {"Origin": "http://127.0.0.1:8000/extra"},
        {"Sec-Fetch-Site": "same-site"},
    ):
        resp = client.get("/api/health", headers=bad_headers)
        assert resp.status_code == 403, f"Expected 403 for {bad_headers}, got {resp.status_code}"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in resp.headers["cache-control"].lower()

    # GET /messages must never create empty session directories on disk.
    probe = client.get("/api/sessions/never-created/messages")
    assert probe.status_code == 200
    assert probe.json()["messages"] == []
    assert not (settings.sessions_dir / "session_never-created").exists()

    # SSE stream errors must never leak raw internal paths or secrets.
    class SecretCrashingAgent:
        async def stream_async(
            self,
            prompt: Any = None,
            *,
            cancel_signal: threading.Event | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            raise RuntimeError("boom /Users/secret/rehab.db?key=SUPER_SECRET")
            yield {}

    secret_client = TestClient(
        create_web_app(
            settings=settings,
            db=db,
            agent_factory=lambda sid: (
                SecretCrashingAgent(),
                SimpleTraceHook(session_id=sid, traces_dir=settings.traces_dir, show_in_cli=False),
            ),
        )
    )
    sse_err = secret_client.post("/api/sessions/s-err/chat", json={"message": "hi"})
    assert sse_err.status_code == 200
    assert "SUPER_SECRET" not in sse_err.text
    assert "/Users/secret" not in sse_err.text
