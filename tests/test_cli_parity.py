"""Offline tests for CLI/Web slash-command parity, Rich rendering, completer, and Typer flags."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console
from typer.testing import CliRunner

from rehab_agent.cli import app as cli_app
from rehab_agent.cli.render import (
    print_context,
    print_help,
    print_kb,
    print_kb_entry,
    print_traces,
    print_usage,
)
from rehab_agent.cli.sessions import resolve_trace_file, validate_lookup_session_id
from rehab_agent.cli.slash_helpers import allocate_new_session_id
from rehab_agent.cli.terminal import PrivateFileHistory, SlashCommandCompleter
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.web.commands import execute_web_slash_command


def _make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    return settings


def test_cli_render_markup_kb_usage_traces_context_and_sessions(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    console = Console(record=True, force_terminal=False, width=200)

    # print_help preserves literal brackets.
    print_help(console)
    help_out = console.export_text()
    assert "/kb [slug]" in help_out
    assert "/channels [add|remove]" in help_out
    assert "/new [name]" in help_out

    # print_context formats None pain scores as "-".
    cond = db.upsert_condition(diagnosis="Knee pain", body_area="knee")
    db.add_checkin(condition_id=cond["id"], notes="No scores entered")
    print_context(console, db)
    ctx_out = console.export_text()
    assert "pain during=-, pain 24h=-" in ctx_out
    assert "pain during=None" not in ctx_out

    # print_kb renders "stale (unknown date)" when age_days is None, and print_kb_entry strips frontmatter.
    db.cache_paper(
        {
            "pmid": "11112222",
            "doi": None,
            "title": "Knee Guideline",
            "authors": "A",
            "journal": "J",
            "pub_year": "2024",
            "pub_types": "Practice Guideline",
            "abstract": "Abs",
            "url": "https://pubmed.ncbi.nlm.nih.gov/11112222/",
        }
    )
    saved = kb.save_topic(
        topic="Knee Rehab",
        body_md="## Overview\n\nLoad gradually [PMID:11112222].",
        cited_sources=["PMID:11112222"],
    )
    kb_file = Path(saved["file_path"])
    kb_file.write_text(
        kb_file.read_text(encoding="utf-8").replace(
            f"last_verified_at: {saved['last_verified_at']}",
            "last_verified_at: not-a-date",
        ),
        encoding="utf-8",
    )
    print_kb(console, kb)
    kb_out = console.export_text()
    assert "stale (unknown date)" in kb_out
    assert "Noned" not in kb_out

    entry = kb.read_topic("knee-rehab")
    assert entry is not None
    print_kb_entry(console, entry)
    entry_out = console.export_text()
    assert "last_verified_at:" not in entry_out
    assert "Load gradually" in entry_out

    # print_usage shows subagent-only usage and escapes timestamps with brackets.
    sub_trace = settings.traces_dir / "trace_subonly.jsonl"
    sub_trace.write_text(
        json.dumps(
            {
                "event": "subagent_invocation_end",
                "usage": {"input_tokens": 300, "output_tokens": 50, "total_tokens": 350},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    print_usage(console, sub_trace, "subonly")
    sub_out = console.export_text()
    assert "350 tokens" in sub_out
    assert "No token usage recorded" not in sub_out

    ts_trace = settings.traces_dir / "trace_ts.jsonl"
    ts_trace.write_text(
        json.dumps(
            {
                "timestamp": "2026-01-01T[/red]12:00:00",
                "event": "invocation_end",
                "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    print_usage(console, ts_trace, "ts")
    assert "[/red]" in console.export_text()

    # print_traces truncates very long errors.
    long_err_trace = settings.traces_dir / "trace_longerr.jsonl"
    long_err = "E" * 300
    long_err_trace.write_text(
        json.dumps(
            {
                "timestamp": "2026-01-01T12:00:00+00:00",
                "event": "tool_end",
                "tool_name": "search_pubmed",
                "status": "error",
                "error": long_err,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    wide_console = Console(record=True, force_terminal=False, width=260)
    print_traces(wide_console, long_err_trace)
    traces_out = wide_console.export_text()
    assert "E" * 165 not in traces_out
    assert "..." in traces_out

    # Lookup validation never invents timestamp IDs, and resolve_trace_file skips trace_.jsonl.
    assert validate_lookup_session_id("???") is None
    assert resolve_trace_file(settings.traces_dir, "???") is None
    empty_only_dir = tmp_path / "empty_traces"
    empty_only_dir.mkdir()
    (empty_only_dir / "trace_.jsonl").write_text("{}\n", encoding="utf-8")
    assert resolve_trace_file(empty_only_dir, None) is None


def test_cli_web_slash_parity_completer_and_typer_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_settings(tmp_path)
    (settings.sessions_dir / "session_existing-one").mkdir()
    db = RehabDatabase(settings.db_path)

    # Web slash parity: reject bare @HandleOnly, @-prefixed names, /new collision, /resume ???.
    bad_ch1 = execute_web_slash_command(
        "/channels add @HandleOnly",
        session_id="s1",
        settings=settings,
        db=db,
    )
    assert bad_ch1["status"] == "error"
    assert "Please provide a channel name" in bad_ch1["markdown"]

    bad_ch2 = execute_web_slash_command(
        "/channels add @First @Second",
        session_id="s1",
        settings=settings,
        db=db,
    )
    assert bad_ch2["status"] == "error"

    dup_new = execute_web_slash_command(
        "/new existing-one",
        session_id="s1",
        settings=settings,
        db=db,
    )
    assert dup_new["status"] == "error"
    assert "already exists" in dup_new["markdown"]

    bad_resume = execute_web_slash_command(
        "/resume ???",
        session_id="s1",
        settings=settings,
        db=db,
    )
    assert bad_resume["status"] == "error"
    assert "`???`" in bad_resume["markdown"]

    # Default /new timestamp deduplication (-2, -3).
    monkeypatch.setattr("rehab_agent.cli.slash_helpers.default_session_id", lambda: "session-ts")
    assert allocate_new_session_id("", ["session-ts", "session-ts-2"]) == "session-ts-3"

    # PrivateFileHistory.store_string enforces 0600 unconditionally.
    hist_path = tmp_path / ".hist"
    hist = PrivateFileHistory(hist_path)
    hist.store_string("first")
    hist_path.chmod(0o644)
    hist.store_string("second")
    assert stat.S_IMODE(hist_path.stat().st_mode) == 0o600

    # SlashCommandCompleter: multiline ignored, /channels subcommands, DB-sourced /kb + TTL cache.
    db.cache_paper(
        {
            "pmid": "99991111",
            "doi": None,
            "title": "Shoulder Paper",
            "authors": "B",
            "journal": "J",
            "pub_year": "2024",
            "pub_types": "Review",
            "abstract": "Abs",
            "url": "https://pubmed.ncbi.nlm.nih.gov/99991111/",
        }
    )
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    kb.save_topic(
        topic="Shoulder Mobility",
        body_md="Mobility work [PMID:99991111].",
        cited_sources=["PMID:99991111"],
    )
    db.upsert_exercise_card(
        name="Wall Slide",
        body_area="shoulder",
        why_it_helps="Upward rotation.",
        cues=["Ribs down"],
    )

    kb_queries = 0
    ex_queries = 0
    orig_list_kb = db.list_kb_topics
    orig_list_ex = db.list_exercise_cards

    def _counting_kb() -> list[Any]:
        nonlocal kb_queries
        kb_queries += 1
        return orig_list_kb()

    def _counting_ex() -> list[Any]:
        nonlocal ex_queries
        ex_queries += 1
        return orig_list_ex()

    monkeypatch.setattr(db, "list_kb_topics", _counting_kb)
    monkeypatch.setattr(db, "list_exercise_cards", _counting_ex)

    completer = SlashCommandCompleter(
        settings.sessions_dir, settings.kb_dir, db=db, cache_ttl_seconds=5.0
    )
    ev = CompleteEvent()
    assert list(completer.get_completions(Document("/kb \nnext line"), ev)) == []
    assert [c.text for c in completer.get_completions(Document("/channels "), ev)] == [
        "list",
        "add",
        "remove",
    ]
    assert list(completer.get_completions(Document("/channels add Foo"), ev)) == []
    assert [c.text for c in completer.get_completions(Document("/kb "), ev)] == [
        "shoulder-mobility"
    ]
    assert [c.text for c in completer.get_completions(Document("/kb sh"), ev)] == [
        "shoulder-mobility"
    ]
    assert [c.text for c in completer.get_completions(Document("/exercises "), ev)] == [
        "wall-slide"
    ]
    assert [c.text for c in completer.get_completions(Document("/exercises w"), ev)] == [
        "wall-slide"
    ]
    # TTL cache prevents re-querying SQLite on consecutive keystrokes.
    assert kb_queries == 1
    assert ex_queries == 1

    # Typer validation: _root hint, conflicting flags, --limit bounds, offline error handling.
    monkeypatch.setenv("REHAB_DATA_DIR", str(settings.data_dir))
    runner = CliRunner()

    bad_ctx = runner.invoke(cli_app, ["--session", "s1", "context"])
    assert bad_ctx.exit_code == 2
    assert "rehab-agent chat --session" in bad_ctx.output
    assert "rehab-agent context --session" not in bad_ctx.output

    bad_kb = runner.invoke(cli_app, ["kb", "shoulder-mobility", "--reindex"])
    assert bad_kb.exit_code == 2
    assert "Cannot combine" in bad_kb.output

    bad_ex = runner.invoke(cli_app, ["exercises", "wall-slide", "--area", "shoulder"])
    assert bad_ex.exit_code == 2
    assert "Cannot combine" in bad_ex.output

    bad_limit = runner.invoke(cli_app, ["search", "shoulder", "--limit", "0"])
    assert bad_limit.exit_code == 2
    bad_limit_hi = runner.invoke(cli_app, ["search", "shoulder", "--limit", "50"])
    assert bad_limit_hi.exit_code == 2

    # Corrupt UTF-8 in KB file is caught cleanly by `rehab-agent kb <slug>` and Web `/kb`.
    (settings.kb_dir / "shoulder-mobility.md").write_bytes(b"\xff\xfeinvalid")
    corrupt_kb = runner.invoke(cli_app, ["kb", "shoulder-mobility"])
    assert corrupt_kb.exit_code == 1
    assert "Error:" in corrupt_kb.output

    web_corrupt = execute_web_slash_command(
        "/kb shoulder-mobility",
        session_id="s1",
        settings=settings,
        db=db,
    )
    assert web_corrupt["status"] == "error"
    assert "Failed to read Topic Knowledge Base" in web_corrupt["markdown"]
