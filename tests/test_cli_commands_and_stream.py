"""Offline unit tests for Typer subcommands and Rich Markdown streaming."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console
from typer.testing import CliRunner

from rehab_agent.agent import create_rehab_agent
from rehab_agent.cli import app, commands
from rehab_agent.cli.terminal import RichMarkdownStreamHandler
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import SimpleTraceHook


def test_typer_help_lists_subcommands() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in (
        "chat",
        "context",
        "kb",
        "exercises",
        "search",
        "channels",
        "sessions",
        "usage",
        "traces",
        "reset",
    ):
        assert cmd in result.output


def test_typer_offline_inspection_subcommands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "140")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    runner = CliRunner()

    # Empty state works cleanly without GEMINI_API_KEY.
    assert runner.invoke(app, ["context"]).exit_code == 0
    assert runner.invoke(app, ["kb"]).exit_code == 0
    assert runner.invoke(app, ["sessions"]).exit_code == 0
    assert runner.invoke(app, ["usage"]).exit_code == 0
    assert runner.invoke(app, ["traces"]).exit_code == 0

    # Seed DB condition, KB topic, saved session, and trace file.
    settings = Settings(gemini_api_key="", gemini_model_id="gemini-test", data_dir=tmp_path)
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    db.upsert_condition(
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        side="left",
    )
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Subacromial Pain Syndrome Clinical Practice Guideline",
            "authors": "Diercks R et al.",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive exercise therapy is first-line treatment.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)
    topic_kb.save_topic(
        topic="Rotator Cuff Tendinopathy",
        body_md="## Load Management\n\nUse graded isometric and isotonic loading.",
        cited_sources=["PMID:32456789"],
    )
    (settings.sessions_dir / "session_shoulder-rehab").mkdir()

    hook = SimpleTraceHook(
        session_id="shoulder-rehab",
        traces_dir=settings.traces_dir,
        console=Console(record=True),
        show_in_cli=False,
    )
    hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "t1",
                    "name": "search_pubmed",
                    "input": {"query": "shoulder"},
                }
            ),
        )
    )
    hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "t1", "name": "search_pubmed"},
                result={"status": "success", "content": [{"text": "ok"}]},
                exception=None,
                duration=0.125,
            ),
        )
    )
    hook.on_after_invocation(
        cast(
            Any,
            SimpleNamespace(
                result=SimpleNamespace(
                    stop_reason="end_turn",
                    metrics=SimpleNamespace(
                        latest_agent_invocation=SimpleNamespace(
                            usage={"inputTokens": 300, "outputTokens": 100, "totalTokens": 400},
                            cycles=[SimpleNamespace()],
                        ),
                        latest_context_size=300,
                    ),
                )
            ),
        )
    )

    ctx_res = runner.invoke(app, ["context"])
    assert ctx_res.exit_code == 0
    assert "Supraspinatus tendinopathy" in ctx_res.output

    kb_list = runner.invoke(app, ["kb"])
    assert kb_list.exit_code == 0
    assert "rotator-cuff-tendinopathy" in kb_list.output

    kb_show = runner.invoke(app, ["kb", "rotator-cuff-tendinopathy"])
    assert kb_show.exit_code == 0
    assert "Load Management" in kb_show.output

    kb_missing = runner.invoke(app, ["kb", "no-such-topic"])
    assert kb_missing.exit_code == 1

    kb_reindex = runner.invoke(app, ["kb", "--reindex"])
    assert kb_reindex.exit_code == 0
    assert "Rebuilt local FTS5 index" in kb_reindex.output

    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Builds posterior rotator cuff endurance.",
        cues=["Pin elbow against ribs"],
        cited_sources=["PMID:32456789"],
    )
    ex_list = runner.invoke(app, ["exercises", "--area", "shoulder"])
    assert ex_list.exit_code == 0
    assert "side-lying-external-rotation" in ex_list.output

    ex_show = runner.invoke(app, ["exercises", "side-lying-external-rotation"])
    assert ex_show.exit_code == 0
    assert "Pin elbow against ribs" in ex_show.output

    ex_missing = runner.invoke(app, ["exercises", "no-such-exercise"])
    assert ex_missing.exit_code == 1

    search_res = runner.invoke(app, ["search", "isometric loading"])
    assert search_res.exit_code == 0
    assert "rotator-cuff-tendinopathy" in search_res.output

    search_bad_scope = runner.invoke(app, ["search", "shoulder", "--scope", "invalid"])
    assert search_bad_scope.exit_code == 1

    sess_res = runner.invoke(app, ["sessions"])
    assert sess_res.exit_code == 0
    assert "shoulder-rehab" in sess_res.output

    usage_res = runner.invoke(app, ["usage"])
    assert usage_res.exit_code == 0
    assert "shoulder-rehab" in usage_res.output
    assert "400" in usage_res.output

    usage_missing = runner.invoke(app, ["usage", "missing-session"])
    assert usage_missing.exit_code == 1

    traces_res = runner.invoke(app, ["traces", "shoulder-rehab"])
    assert traces_res.exit_code == 0
    assert "search_pubmed" in traces_res.output

    traces_missing = runner.invoke(app, ["traces", "missing-session"])
    assert traces_missing.exit_code == 1

    # Trusted YouTube channels CLI subcommands work offline.
    ch_list = runner.invoke(app, ["channels"])
    assert ch_list.exit_code == 0
    assert "E3 Rehab" in ch_list.output
    assert "Squat University" in ch_list.output
    assert "The Kneesovertoesguy" in ch_list.output

    ch_add = runner.invoke(
        app,
        [
            "channels",
            "add",
            "Barbell Medicine",
            "--handle",
            "@BarbellMedicine",
            "--focus",
            "Pain science",
        ],
    )
    assert ch_add.exit_code == 0
    assert "Barbell Medicine" in ch_add.output

    ch_rm = runner.invoke(app, ["channels", "remove", "Barbell Medicine"])
    assert ch_rm.exit_code == 0

    ch_rm_missing = runner.invoke(app, ["channels", "remove", "NoSuchChannel"])
    assert ch_rm_missing.exit_code == 1


def test_typer_root_and_chat_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str | None, bool]] = []

    def _fake_start_chat(*, session: str | None, no_trace_output: bool) -> None:
        calls.append((session, no_trace_output))

    monkeypatch.setattr(commands, "start_chat", _fake_start_chat)
    runner = CliRunner()

    assert runner.invoke(app, ["--session", "shoulder-rehab", "--no-trace-output"]).exit_code == 0
    assert runner.invoke(app, ["chat", "-s", "knee-rehab"]).exit_code == 0
    assert calls == [("shoulder-rehab", True), ("knee-rehab", False)]


def test_typer_chat_exits_nonzero_on_missing_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("rehab_agent.config.load_dotenv", lambda *args, **kwargs: False)

    runner = CliRunner()
    result = runner.invoke(app, ["chat"])
    assert result.exit_code == 1
    assert "Configuration error" in result.output


def test_rich_markdown_stream_handler_streams_and_flushes_preamble() -> None:
    console = Console(record=True, force_terminal=False)
    handler = RichMarkdownStreamHandler(console)

    # Calling outside a turn is a safe no-op.
    handler(data="ignored")

    with handler.turn():
        handler(data="Checking **PubMed** first.")
        handler(
            event={
                "contentBlockStart": {
                    "start": {"toolUse": {"name": "search_pubmed", "toolUseId": "t1"}}
                }
            }
        )
        handler(data="## Final Plan\n\n")
        handler(data="- Isometric holds")

    output = console.export_text()
    assert "Checking PubMed first." in output
    assert handler._live is None
    assert handler._buffer == []


def test_rich_markdown_stream_handler_clears_long_output_before_live_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    buf = io.StringIO()
    console = Console(
        file=buf,
        force_terminal=True,
        width=80,
        height=16,
        color_system="truecolor",
    )
    handler = RichMarkdownStreamHandler(console)
    long_md = "\n\n".join(f"### Section {i}\nDetail paragraph {i}." for i in range(1, 25))

    with handler.turn():
        handler(data=long_md)

    # Live.stop() must not flush the overflowed tail ("Section 24") into scrollback;
    # the caller prints the full final Markdown once after the turn ends.
    assert "Section 24" not in buf.getvalue()


def test_create_rehab_agent_accepts_custom_callback_handler(tmp_path: Path) -> None:
    settings = Settings(gemini_api_key="test-key", gemini_model_id="gemini-test", data_dir=tmp_path)
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    console = Console(record=True)
    handler = RichMarkdownStreamHandler(console)

    agent, _ = create_rehab_agent(
        settings=settings,
        db=db,
        session_id="stream-test",
        console=console,
        callback_handler=handler,
    )
    assert agent.callback_handler is handler
