"""Tests for Topic Knowledge Base Strands tool error handling."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.kb import create_kb_tools


def test_kb_tools_catch_os_and_unicode_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = RehabDatabase(tmp_path / "kb.db")
    kb = TopicKnowledgeBase(db, tmp_path / "kb")
    tools = {t.tool_name: t for t in create_kb_tools(kb)}

    def raise_os_error(*, now: datetime | None = None) -> list[dict[str, object]]:
        raise OSError("disk read failed")

    def raise_unicode_error(_slug: str, *, now: datetime | None = None) -> dict[str, object] | None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")

    monkeypatch.setattr(kb, "list_topics", raise_os_error)
    monkeypatch.setattr(kb, "read_topic", raise_unicode_error)

    list_res = json.loads(tools["list_topic_kbs"]())
    assert list_res["status"] == "error"
    assert "disk read failed" in list_res["error"]

    read_res = json.loads(tools["read_topic_kb"](slug="shoulder"))
    assert read_res["status"] == "error"
    assert "Failed to read Topic Knowledge Base" in read_res["error"]
