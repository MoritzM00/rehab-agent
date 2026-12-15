"""Offline hardening tests for tracing thread safety, reset integrity, and FS permissions."""

from __future__ import annotations

import json
import sqlite3
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.reset import _reset_database, inspect_reset_scope
from rehab_agent.storage.schema import SCHEMA_SQL
from rehab_agent.tracing import SimpleTraceHook, read_trace_events, summarize_session_usage
from rehab_agent.utils.fs import (
    append_private_line,
    ensure_private_sqlite_files,
    touch_private_file,
)


def _make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    return settings


def test_tracing_validation_thread_safety_markup_and_orphan_subagent_reset(
    tmp_path: Path,
) -> None:
    for bad_id in ("", "../escape", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            SimpleTraceHook(session_id=bad_id, traces_dir=tmp_path, show_in_cli=False)

    console = Console(record=True, force_terminal=False)
    hook = SimpleTraceHook(
        session_id="parallel-safe",
        traces_dir=tmp_path,
        console=console,
        show_in_cli=True,
        agent_name="agent[/bold]",
    )
    child = hook.create_child_hook(agent_name="sub[/cyan]")

    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            target = child if idx % 2 else hook
            target.on_before_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={
                            "toolUseId": f"tu-{idx}",
                            "name": f"tool[/red]-{idx}",
                            "input": {"q": "[/bold]"},
                        }
                    ),
                )
            )
            target.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"toolUseId": f"tu-{idx}", "name": f"tool[/red]-{idx}"},
                        result={"status": "ok", "content": [{"text": "ok"}]},
                        exception=RuntimeError("err [/green]") if idx == 0 else None,
                        duration=0.01,
                    ),
                )
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    events = read_trace_events(hook.trace_file, limit=None)
    assert len(events) == 24
    assert "tool[/red]-0" in console.export_text()

    # Orphaned subagent tokens from a crashed turn must NOT bleed into the next turn.
    orphan_trace = tmp_path / "trace_orphan.jsonl"
    records = [
        {"event": "invocation_start"},
        {"event": "subagent_invocation_end", "usage": {"input_tokens": 500, "output_tokens": 50}},
        # Turn 1 crashed (no invocation_end); Turn 2 starts fresh:
        {"event": "invocation_start"},
        {
            "event": "invocation_end",
            "timestamp": "2026-01-01T00:00:01+00:00",
            "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            "context_size": 100,
        },
    ]
    orphan_trace.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    summary = summarize_session_usage(orphan_trace)
    assert summary["totals"]["turn_count"] == 1
    assert summary["totals"]["subagent_tokens"] == 550
    assert summary["turns"][0]["total_tokens"] == 120


def test_reset_inspect_readonly_pre_v6_wal_busy_and_fs_permissions(tmp_path: Path) -> None:
    # 1. Pre-v6 (v1-only) SQLite DB: inspect_reset_scope must NOT mutate or create -wal/-shm.
    settings = Settings(gemini_api_key="", gemini_model_id="test", data_dir=tmp_path / "v1data")
    settings.data_dir.mkdir(parents=True)
    conn = sqlite3.connect(settings.db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT INTO conditions (diagnosis, body_area, created_at, updated_at) "
            "VALUES ('Knee pain', 'knee', '2025-01-01', '2025-01-01')"
        )
        conn.execute("PRAGMA user_version = 1;")
        conn.commit()
    finally:
        conn.close()

    before_bytes = settings.db_path.read_bytes()
    counts = inspect_reset_scope(settings)
    assert counts["conditions"] == 1
    assert counts["exercise_cards"] == 0
    assert counts["trusted_channels"] == 0
    assert counts["channels_differ_from_defaults"] is False
    assert settings.db_path.read_bytes() == before_bytes
    assert not Path(f"{settings.db_path}-wal").exists()
    assert not Path(f"{settings.db_path}-shm").exists()
    with sqlite3.connect(settings.db_path) as check_conn:
        assert check_conn.execute("PRAGMA user_version;").fetchone()[0] == 1

    # 2. WAL busy check in _reset_database raises RuntimeError when another reader holds WAL
    #    or when PRAGMA wal_checkpoint(TRUNCATE) reports busy != 0.
    wal_settings = _make_settings(tmp_path / "wal")
    wal_db = RehabDatabase(wal_settings.db_path)
    wal_db.upsert_condition(diagnosis="Shoulder", body_area="shoulder")
    reader = sqlite3.connect(wal_settings.db_path)
    try:
        reader.execute("BEGIN DEFERRED;")
        reader.execute("SELECT COUNT(*) FROM conditions;").fetchone()
        with pytest.raises((RuntimeError, sqlite3.OperationalError)):
            _reset_database(wal_settings.db_path, "personal")
    finally:
        reader.rollback()
        reader.close()

    # Explicitly verify busy != 0 triggers the friendly RuntimeError message.
    real_connect = sqlite3.connect

    class _BusyWalConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        @property
        def row_factory(self) -> Any:
            return self._inner.row_factory

        @row_factory.setter
        def row_factory(self, value: Any) -> None:
            self._inner.row_factory = value

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if "wal_checkpoint" in sql.lower():
                return SimpleNamespace(fetchone=lambda: (1, 4, 2))
            return self._inner.execute(sql, *args, **kwargs)

        def close(self) -> None:
            self._inner.close()

    def _patched_connect(path: Path, *args: Any, **kwargs: Any) -> Any:
        conn_obj = real_connect(path, *args, **kwargs)
        if kwargs.get("isolation_level") is None and "isolation_level" in kwargs:
            return _BusyWalConn(conn_obj)
        return conn_obj

    from rehab_agent.storage import reset as reset_mod

    orig_connect = reset_mod.sqlite3.connect
    try:
        reset_mod.sqlite3.connect = cast(Any, _patched_connect)
        with pytest.raises(RuntimeError, match="currently in use by another process"):
            _reset_database(wal_settings.db_path, "personal")
    finally:
        reset_mod.sqlite3.connect = orig_connect

    # 3. Private FS helpers enforce 0700 parent dir and 0600 on files and SQLite sidecars.
    nested = tmp_path / "perm_dir" / "sub" / "notes.log"
    touch_private_file(nested)
    assert stat.S_IMODE(nested.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(nested.stat().st_mode) == 0o600
    nested.chmod(0o644)
    append_private_line(nested, "hello")
    assert stat.S_IMODE(nested.stat().st_mode) == 0o600

    fake_db = tmp_path / "fake.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{fake_db}{suffix}")
        p.write_bytes(b"x")
        p.chmod(0o644)
    ensure_private_sqlite_files(fake_db)
    for suffix in ("", "-wal", "-shm"):
        assert stat.S_IMODE(Path(f"{fake_db}{suffix}").stat().st_mode) == 0o600
