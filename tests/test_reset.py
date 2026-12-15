"""Offline unit and CLI tests for scoped local data reset (`rehab-agent reset`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rehab_agent.cli import app
from rehab_agent.config import Settings
from rehab_agent.storage.db import DEFAULT_TRUSTED_CHANNELS, RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.reset import (
    has_anything_to_reset,
    inspect_reset_scope,
    reset_local_data,
)
from rehab_agent.storage.schema import SCHEMA_VERSION


def _seed_full_local_state(tmp_path: Path) -> Settings:
    """Populate personal data, KBs, exercise cards, caches, sessions, traces, and custom channels."""
    settings = Settings(gemini_api_key="", gemini_model_id="gemini-test", data_dir=tmp_path)
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)

    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Subacromial Pain Syndrome Clinical Practice Guideline",
            "authors": "Diercks R et al.",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive rotator cuff loading reduces shoulder pain.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    db.cache_video(
        {
            "video_id": "abc12345678",
            "title": "Rotator Cuff Rehab Exercises",
            "channel_id": "UC123",
            "channel_title": "E3 Rehab",
            "published_at": "2024-01-15",
            "duration_seconds": 600,
            "description": "Evidence-based shoulder rehab exercises.",
            "chapters": [],
            "transcript": "External rotation loads the infraspinatus.",
            "transcript_language": "en",
            "extracted_citations": ["PMID:32456789"],
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "is_trusted_channel": True,
        }
    )
    db.upsert_trusted_channel(
        name="Barbell Medicine",
        handle="@BarbellMedicine",
        focus="Pain science and barbell rehab",
    )

    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)
    topic_kb.save_topic(
        topic="Rotator Cuff Tendinopathy",
        body_md="## Load Management\n\nGraded isometric and isotonic cuff loading.",
        cited_sources=["PMID:32456789", "YT:abc12345678"],
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Strengthens infraspinatus and teres minor.",
        cues=["Pin elbow against ribs"],
        demo_videos=["YT:abc12345678"],
        cited_sources=["PMID:32456789"],
    )

    condition = db.upsert_condition(
        diagnosis="Left supraspinatus tendinopathy",
        body_area="shoulder",
        side="left",
        doctor_precautions="Avoid painful overhead pressing",
    )
    db.save_plan(
        condition_id=condition["id"],
        title="Shoulder Phase 1",
        understanding_md="Calm irritated tendon and rebuild load tolerance.",
        action_plan_md="Side-lying external rotation 3x12.",
        cited_sources=["PMID:32456789", "YT:abc12345678"],
        require_verified_sources=True,
    )
    db.add_checkin(
        condition_id=condition["id"],
        pain_during=2,
        pain_24h=1,
        completed_summary="3x12 external rotation",
    )

    session_dir = settings.sessions_dir / "session_shoulder-rehab"
    session_dir.mkdir(parents=True)
    (session_dir / "session.json").write_text("{}", encoding="utf-8")
    (settings.traces_dir / "trace_shoulder-rehab.jsonl").write_text("{}\n", encoding="utf-8")
    settings.history_path.write_text("+hello\n", encoding="utf-8")

    return settings


def test_inspect_on_missing_data_dir_does_not_create_files(tmp_path: Path) -> None:
    missing_dir = tmp_path / "does-not-exist"
    settings = Settings(gemini_api_key="", gemini_model_id="gemini-test", data_dir=missing_dir)

    counts = inspect_reset_scope(settings)
    assert not missing_dir.exists()
    assert not has_anything_to_reset(counts, "personal")
    assert not has_anything_to_reset(counts, "kb")
    assert not has_anything_to_reset(counts, "all")


def test_reset_personal_only_preserves_kb_exercises_caches_and_channels(tmp_path: Path) -> None:
    settings = _seed_full_local_state(tmp_path)

    before = inspect_reset_scope(settings)
    assert before["conditions"] == 1
    assert before["plans"] == 1
    assert before["checkins"] == 1
    assert before["sessions"] == 1
    assert before["traces"] == 1
    assert before["cli_history"] is True
    assert before["kb_topics"] == 1
    assert before["exercise_cards"] == 1
    assert before["papers"] == 1
    assert before["videos"] == 1

    reset_local_data(settings, scope="personal")

    after = inspect_reset_scope(settings)
    assert after["conditions"] == 0
    assert after["plans"] == 0
    assert after["checkins"] == 0
    assert after["sessions"] == 0
    assert after["traces"] == 0
    assert after["cli_history"] is False
    assert not has_anything_to_reset(after, "personal")

    # KB, exercise cards, caches, and custom trusted channels remain intact.
    assert after["kb_topics"] == 1
    assert after["kb_files"] == 1
    assert after["exercise_cards"] == 1
    assert after["papers"] == 1
    assert after["videos"] == 1
    assert after["channels_differ_from_defaults"] is True

    # Verify foreign-key cascaded link tables are empty and IDs restart at #1.
    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM plan_sources").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM plan_videos").fetchone()[0] == 0
    finally:
        conn.close()

    db = RehabDatabase(settings.db_path)
    new_cond = db.upsert_condition(diagnosis="Knee tendinopathy", body_area="knee")
    assert new_cond["id"] == 1

    # FTS5 search still finds preserved KB, exercise card, paper, and video.
    assert db.search_knowledge("rotator cuff", scope="topics")
    assert db.search_knowledge("infraspinatus", scope="exercises")
    assert db.search_knowledge("subacromial", scope="papers")
    assert db.search_knowledge("rotator cuff", scope="videos")

    # Permissions remain owner-only.
    assert (settings.db_path.stat().st_mode & 0o777) == 0o600
    assert (settings.sessions_dir.stat().st_mode & 0o777) == 0o700
    assert (settings.traces_dir.stat().st_mode & 0o777) == 0o700


def test_reset_include_kb_clears_kb_and_exercises_but_keeps_caches_and_channels(
    tmp_path: Path,
) -> None:
    settings = _seed_full_local_state(tmp_path)

    reset_local_data(settings, scope="kb")

    after = inspect_reset_scope(settings)
    assert after["conditions"] == 0
    assert after["plans"] == 0
    assert after["checkins"] == 0
    assert after["sessions"] == 0
    assert after["traces"] == 0
    assert after["cli_history"] is False
    assert after["kb_topics"] == 0
    assert after["kb_files"] == 0
    assert after["exercise_cards"] == 0
    assert not has_anything_to_reset(after, "kb")

    # Caches and custom channels are preserved.
    assert after["papers"] == 1
    assert after["videos"] == 1
    assert after["channels_differ_from_defaults"] is True

    db = RehabDatabase(settings.db_path)
    assert db.search_knowledge("rotator cuff", scope="topics") == []
    assert db.search_knowledge("infraspinatus", scope="exercises") == []
    assert db.search_knowledge("subacromial", scope="papers")
    assert db.search_knowledge("rotator cuff", scope="videos")
    assert any(ch["name"] == "Barbell Medicine" for ch in db.list_trusted_channels())
    assert (settings.kb_dir.stat().st_mode & 0o777) == 0o700


def test_reset_all_clears_caches_and_reseeds_default_channels(tmp_path: Path) -> None:
    settings = _seed_full_local_state(tmp_path)
    db = RehabDatabase(settings.db_path)
    db.remove_trusted_channel("E3 Rehab")

    reset_local_data(settings, scope="all")

    after = inspect_reset_scope(settings)
    assert after["conditions"] == 0
    assert after["kb_topics"] == 0
    assert after["kb_files"] == 0
    assert after["exercise_cards"] == 0
    assert after["papers"] == 0
    assert after["videos"] == 0
    assert after["channels_differ_from_defaults"] is False
    assert not has_anything_to_reset(after, "all")

    db_after = RehabDatabase(settings.db_path)
    assert db_after.get_schema_version() == SCHEMA_VERSION
    assert db_after.search_knowledge("rotator cuff", scope="all") == []
    channel_names = {ch["name"] for ch in db_after.list_trusted_channels()}
    assert channel_names == {name for name, _, _ in DEFAULT_TRUSTED_CHANNELS}
    assert (settings.db_path.stat().st_mode & 0o777) == 0o600


def test_reset_cli_prompt_cancel_and_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "140")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    runner = CliRunner()

    # Empty data dir exits cleanly without prompting.
    empty_res = runner.invoke(app, ["reset"])
    assert empty_res.exit_code == 0
    assert "Nothing to reset" in empty_res.output

    settings = _seed_full_local_state(tmp_path)

    # Declining confirmation leaves all data intact.
    cancel_res = runner.invoke(app, ["reset"], input="n\n")
    assert cancel_res.exit_code == 0
    assert "Reset Personal Data" in cancel_res.output
    assert "Reset cancelled." in cancel_res.output
    assert inspect_reset_scope(settings)["conditions"] == 1

    # Confirming default reset clears personal data while keeping KB & caches.
    personal_res = runner.invoke(app, ["reset"], input="y\n")
    assert personal_res.exit_code == 0
    assert "Reset complete." in personal_res.output
    counts = inspect_reset_scope(settings)
    assert counts["conditions"] == 0
    assert counts["kb_topics"] == 1
    assert counts["papers"] == 1

    # --include-kb --yes clears KB and exercise cards while keeping caches.
    kb_res = runner.invoke(app, ["reset", "--include-kb", "--yes"])
    assert kb_res.exit_code == 0
    assert "Reset Personal Data + Knowledge Base" in kb_res.output
    counts = inspect_reset_scope(settings)
    assert counts["kb_topics"] == 0
    assert counts["exercise_cards"] == 0
    assert counts["papers"] == 1

    # --all -y wipes caches and restores default trusted channels.
    all_res = runner.invoke(app, ["reset", "--all", "-y"])
    assert all_res.exit_code == 0
    assert "Reset All Local Data" in all_res.output
    counts = inspect_reset_scope(settings)
    assert counts["papers"] == 0
    assert counts["videos"] == 0
    assert counts["channels_differ_from_defaults"] is False

    # Running --all again reports nothing left to reset.
    again_res = runner.invoke(app, ["reset", "--all"])
    assert again_res.exit_code == 0
    assert "Nothing to reset" in again_res.output


def test_reset_busy_db_aborts_before_deleting_any_rows(tmp_path: Path) -> None:
    settings = _seed_full_local_state(tmp_path)

    # Hold an open read transaction (simulating an active rehab-agent web process).
    blocker = sqlite3.connect(settings.db_path)
    try:
        blocker.execute("BEGIN;")
        blocker.execute("SELECT COUNT(*) FROM conditions;").fetchall()

        with pytest.raises(RuntimeError, match="currently in use"):
            reset_local_data(settings, scope="all")
    finally:
        blocker.close()

    # Every single row and file must still be intact (no partial wipe!).
    after = inspect_reset_scope(settings)
    assert after["conditions"] == 1
    assert after["plans"] == 1
    assert after["checkins"] == 1
    assert after["kb_topics"] == 1
    assert after["exercise_cards"] == 1
    assert after["papers"] == 1
    assert after["videos"] == 1
    assert after["sessions"] == 1
    assert after["traces"] == 1
    assert after["cli_history"] is True


def test_reset_ignores_top_level_dir_symlinks_and_cleans_dangling_history_symlink(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside_target = tmp_path / "outside_precious"
    outside_target.mkdir()
    precious_file = outside_target / "keep.txt"
    precious_file.write_text("do not delete", encoding="utf-8")

    settings = Settings(gemini_api_key="", gemini_model_id="gemini-test", data_dir=data_dir)
    settings.sessions_dir.symlink_to(outside_target, target_is_directory=True)
    settings.kb_dir.symlink_to(outside_target, target_is_directory=True)
    settings.history_path.symlink_to(tmp_path / "nonexistent_target")

    counts = inspect_reset_scope(settings)
    assert counts["sessions"] == 0
    assert counts["kb_files"] == 0
    assert counts["cli_history"] is True

    reset_local_data(settings, scope="kb")

    # Outside symlink target and its files must NEVER be cleared.
    assert precious_file.exists()
    assert precious_file.read_text(encoding="utf-8") == "do not delete"
    # Dangling history symlink must be removed cleanly.
    assert not settings.history_path.exists()
    assert not settings.history_path.is_symlink()
