"""Tests for Rich Markdown streaming, banners, search results, and markup escaping."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console
from typer.testing import CliRunner

from rehab_agent.cli import app as cli_app
from rehab_agent.cli import commands
from rehab_agent.cli.render import (
    print_banner,
    print_channels,
    print_context,
    print_exercise_card,
    print_kb,
    print_search_results,
    print_traces,
)
from rehab_agent.cli.sessions import (
    list_saved_sessions,
    resolve_trace_file,
    sanitize_session_id,
)
from rehab_agent.cli.terminal import (
    RichMarkdownStreamHandler,
    SlashCommandCompleter,
)
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KnowledgeSearchHit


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


def _make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    return settings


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
