"""Tests for offline Web UI slash commands and knowledge Markdown rendering."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fastapi.testclient import TestClient

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KnowledgeSearchHit
from rehab_agent.web.app import create_web_app
from rehab_agent.web.render import (
    render_context_md,
    render_exercise_card_md,
    render_search_results_md,
)
from rehab_agent.web.sessions import load_session_history


def test_web_slash_commands_work_offline_without_api_key(
    tmp_path: Path,
    make_web_settings: Callable[..., Settings],
    seed_strands_session: Callable[[Path, Path, str], None],
) -> None:
    settings = make_web_settings(tmp_path, api_key="")
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    seed_strands_session(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")

    # Seed a verified paper, KB topic, condition, plan, and check-in.
    db.cache_paper(
        {
            "pmid": "39000001",
            "doi": "10.1000/test-saps",
            "title": "Progressive Loading for Subacromial Pain",
            "authors": "Smith A",
            "journal": "JOSPT",
            "pub_year": "2025",
            "pub_types": "Systematic Review",
            "abstract": "Progressive exercise reduces shoulder pain.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/39000001/",
        }
    )
    kb.save_topic(
        topic="Subacromial Pain Syndrome",
        body_md="### Overview\nTargeted loading improves outcomes [PMID:39000001].",
        cited_sources=["PMID:39000001"],
    )
    cond = db.upsert_condition(
        diagnosis="Subacromial Pain Syndrome",
        body_area="shoulder",
        side="right",
        doctor_precautions="No overhead movements",
        equipment="Dumbbells and bands",
    )
    db.save_plan(
        condition_id=cond["id"],
        title="Phase 1 Protected Loading",
        understanding_md="Keep pain <= 3/10 [PMID:39000001].",
        action_plan_md="Side-lying ER 3x12.",
        cited_sources=["PMID:39000001"],
    )
    db.add_checkin(
        condition_id=cond["id"],
        pain_during=2,
        pain_24h=1,
        completed_summary="Completed Phase 1",
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Strengthens infraspinatus.",
        cues=["Pin elbow with rolled towel"],
        cited_sources=["PMID:39000001"],
    )

    client = TestClient(create_web_app(settings=settings, db=db))

    # 1. GET /api/commands exposes slash command metadata and KB slugs.
    cmds_resp = client.get("/api/commands")
    assert cmds_resp.status_code == 200
    cmds_payload = cmds_resp.json()
    cmd_names = [c["name"] for c in cmds_payload["commands"]]
    assert "/help" in cmd_names
    assert "/context" in cmd_names
    assert "/kb" in cmd_names
    assert "/quit" not in cmd_names
    assert cmds_payload["kb_slugs"] == ["subacromial-pain-syndrome"]

    # 2. Non-slash payload is rejected with 400.
    bad_resp = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "hello world"},
    )
    assert bad_resp.status_code == 400

    # 3. /help, /context, /kb, /usage, /traces, /sessions all run locally without GEMINI_API_KEY.
    help_res = client.post("/api/sessions/shoulder-rehab/command", json={"command": "/help"}).json()
    assert help_res["status"] == "ok"
    assert "`/context`" in help_res["markdown"]

    ctx_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/context"}
    ).json()
    assert ctx_res["status"] == "ok"
    assert "Subacromial Pain Syndrome" in ctx_res["markdown"]
    assert "No overhead movements" in ctx_res["markdown"]
    assert "Phase 1 Protected Loading" in ctx_res["markdown"]

    kb_list_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/kb"}
    ).json()
    assert kb_list_res["status"] == "ok"
    assert "subacromial-pain-syndrome" in kb_list_res["markdown"]

    kb_entry_res = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/kb subacromial-pain-syndrome"},
    ).json()
    assert kb_entry_res["status"] == "ok"
    assert "Targeted loading improves outcomes" in kb_entry_res["markdown"]

    kb_missing_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/kb missing-slug"}
    ).json()
    assert kb_missing_res["status"] == "error"

    ex_list_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/exercises"}
    ).json()
    assert ex_list_res["status"] == "ok"
    assert "side-lying-external-rotation" in ex_list_res["markdown"]

    ex_card_res = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/exercises side-lying-external-rotation"},
    ).json()
    assert ex_card_res["status"] == "ok"
    assert "Pin elbow with rolled towel" in ex_card_res["markdown"]

    search_res = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/search infraspinatus"},
    ).json()
    assert search_res["status"] == "ok"
    assert "side-lying-external-rotation" in search_res["markdown"]

    usage_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/usage"}
    ).json()
    assert usage_res["status"] == "ok"
    assert "520" in usage_res["markdown"]

    traces_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/traces"}
    ).json()
    assert traces_res["status"] == "ok"
    assert "get_patient_overview" in traces_res["markdown"]

    sessions_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/sessions"}
    ).json()
    assert sessions_res["status"] == "ok"
    assert "`shoulder-rehab` *(active)*" in sessions_res["markdown"]

    # 4. /channels add and remove mutate SQLite cleanly.
    add_ch = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": '/channels add "Prehab Guys" @ThePrehabGuys'},
    ).json()
    assert add_ch["status"] == "ok"
    assert "Prehab Guys" in add_ch["markdown"]

    rm_ch = client.post(
        "/api/sessions/shoulder-rehab/command",
        json={"command": "/channels remove @ThePrehabGuys"},
    ).json()
    assert rm_ch["status"] == "ok"
    assert "Removed trusted channel" in rm_ch["markdown"]

    # 5. /resume and /new return session-switching actions.
    resume_ok = client.post(
        "/api/sessions/other/command", json={"command": "/resume shoulder-rehab"}
    ).json()
    assert resume_ok["status"] == "ok"
    assert resume_ok["action"] == "switch_session"
    assert resume_ok["target_session_id"] == "shoulder-rehab"

    resume_missing = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/resume nope"}
    ).json()
    assert resume_missing["status"] == "error"
    assert resume_missing["action"] == "none"

    new_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/new Knee Rehab!"}
    ).json()
    assert new_res["status"] == "ok"
    assert new_res["action"] == "new_session"
    assert new_res["target_session_id"] == "Knee-Rehab"

    # 6. Unknown command and /quit return graceful local responses without touching history.
    unknown_res = client.post(
        "/api/sessions/shoulder-rehab/command", json={"command": "/bogus"}
    ).json()
    assert unknown_res["status"] == "error"
    assert "Unknown command" in unknown_res["markdown"]

    quit_res = client.post("/api/sessions/shoulder-rehab/command", json={"command": "/quit"}).json()
    assert quit_res["status"] == "ok"
    assert "Ctrl+C" in quit_res["markdown"]

    # Running slash commands never pollutes Strands FileSessionManager history.
    history = load_session_history(settings.sessions_dir, settings.traces_dir, "shoulder-rehab")
    assert len(history) == 2


def test_web_search_rendering_parity_and_markdown_escaping(tmp_path: Path) -> None:
    hits: list[KnowledgeSearchHit] = [
        {
            "entity_type": "topic",
            "entity_id": "rotator-cuff",
            "title": "Rotator Cuff Tendinopathy",
            "snippet": "Graded loading",
            "score": -1.0,
            "metadata": {
                "slug": "rotator-cuff",
                "is_stale": False,
                "evidence_tier": "clinical_practice_guideline",
            },
        },
        {
            "entity_type": "exercise",
            "entity_id": "side-lying-er",
            "title": "Side-Lying ER",
            "snippet": "Posterior cuff",
            "score": -0.9,
            "metadata": {
                "slug": "side-lying-er",
                "body_area": "shoulder",
                "demo_videos": [{"video_id": "abc12345678"}],
            },
        },
        {
            "entity_type": "video",
            "entity_id": "abc12345678",
            "title": "Shoulder Guide",
            "snippet": "Exercise demo",
            "score": -0.8,
            "metadata": {
                "citation": "YT:abc12345678",
                "channel_title": "E3 Rehab",
                "is_trusted_channel": True,
                "matching_chapters": [{"time": "5:45", "title": "External Rotation"}],
            },
        },
        {
            "entity_type": "paper",
            "entity_id": "pmid:32456789",
            "title": "JOSPT CPG",
            "snippet": "First-line care",
            "score": -0.7,
            "metadata": {"citation": "PMID:32456789", "pub_year": "2020"},
        },
    ]
    md = render_search_results_md("shoulder", hits)
    assert "clinical_practice_guideline" in md
    assert "shoulder · 1 video(s)" in md
    assert "E3 Rehab · Trusted" in md
    assert "ch 5:45 External Rotation" in md
    assert "[PMID:32456789 2020]" in md

    # Escapes [ and ] in link titles and collapses multi-line context notes.
    card_md = render_exercise_card_md(
        {
            "slug": "test-ex",
            "name": "Test Exercise",
            "aliases": [],
            "body_area": "shoulder",
            "target_tissues": "cuff",
            "movement_pattern": "",
            "equipment": "band",
            "why_it_helps": "Builds capacity",
            "cues": ["Keep elbow tucked"],
            "regressions": [],
            "progressions": [],
            "precautions": "",
            "revision": 1,
            "demo_video_count": 1,
            "paper_count": 1,
            "created_at": "2026-01-01",
            "updated_at": "2026-01-01",
            "demo_videos": [
                {
                    "video_id": "abc12345678",
                    "citation": "YT:abc12345678",
                    "title": "Shoulder [Part 1]",
                    "channel_title": "E3 Rehab",
                    "is_trusted_channel": True,
                    "start_seconds": 0,
                    "chapter_title": "",
                    "url": "https://www.youtube.com/watch?v=abc12345678",
                }
            ],
            "verified_sources": [
                {
                    "cache_key": "pmid:1",
                    "pmid": "1",
                    "doi": None,
                    "title": "Study [Updated]",
                    "authors": "",
                    "journal": "",
                    "pub_year": "2025",
                    "pub_types": "",
                    "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
                }
            ],
        }
    )
    assert r"[Shoulder \[Part 1\]]" in card_md
    assert r"[Study \[Updated\]]" in card_md

    db = RehabDatabase(tmp_path / "ctx.db")
    db.upsert_condition(
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        onset_notes="Line one\nLine two",
        doctor_precautions="No overhead\nNo behind-neck",
    )
    ctx_md = render_context_md(db)
    assert "- **History:** Line one Line two" in ctx_md
    assert "- **Doctor Precautions:** No overhead No behind-neck" in ctx_md
