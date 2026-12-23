"""Offline batch identity, evidence isolation and stale-writer regressions."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.curator import create_curator_tool

from .helpers import _make_settings, _seed_paper_and_video

DEMO = "https://www.youtube.com/watch?v=abc12345678&t=30s"
OTHER = "https://www.youtube.com/watch?v=abc12345678&t=60s"
DRAFT = {
    "request_id": "r1",
    "name": "Spanish Squat",
    "body_area": "knee",
    "why_it_helps": "Synthetic rationale",
    "cues": ["Controlled movement"],
}


def test_same_name_variants_in_reverse_order(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "batch.db")
    _seed_paper_and_video(db)
    prompts: list[str] = []

    def generate(*, user_prompt: str, **kwargs: object) -> str:
        prompts.append(user_prompt)
        return json.dumps(
            {
                "cards": [
                    {
                        **DRAFT,
                        "request_id": "r2",
                        "demo_videos": [DEMO, OTHER],
                        "cited_sources": ["PMID:39045713"],
                    },
                    {**DRAFT, "demo_videos": [OTHER, DEMO], "cited_sources": ["PMID:39045713"]},
                ]
            }
        )

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)
    exercises = [
        {
            "name": "Spanish Squat",
            "equipment": "band",
            "demo_videos": [DEMO],
            "cited_sources": ["PMID:39045713"],
        },
        {"name": "Spanish Squat", "equipment": "cable", "demo_videos": [OTHER]},
    ]
    result = json.loads(prepare(exercises=exercises, include_videos=False))
    assert "request_id: r1" in prompts[0] and "request_id: r2" in prompts[0]
    assert result["count"] == 2
    cards = {card["request_id"]: card for card in result["cards"]}
    assert cards["r1"]["slug"] == "spanish-squat"
    assert cards["r2"]["slug"] == "spanish-squat-cable"
    assert cards["r1"]["paper_count"] == 1 and cards["r2"]["paper_count"] == 0
    assert [v["url"] for v in cards["r1"]["demo_videos"]] == [DEMO]
    assert [v["url"] for v in cards["r2"]["demo_videos"]] == [OTHER]
    assert json.loads(prepare(exercises=exercises, include_videos=False))["reused_count"] == 2
    assert len(prompts) == 1


def test_invalid_ids_do_not_write_even_first_duplicate(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "batch.db")

    def generate(**kwargs: object) -> str:
        return json.dumps(
            {
                "cards": [
                    DRAFT,
                    {"request_id": "r1"},
                    {**DRAFT, "request_id": None},
                    {**DRAFT, "request_id": "r99"},
                ]
            }
        )

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)
    result = json.loads(prepare(exercises=["Spanish Squat", "Row"], include_videos=False))
    assert result["count"] == 0
    warnings = " ".join(result["warnings"])
    for message in [
        "Duplicate request_id r1",
        "without request_id",
        "unexpected request_id r99",
        "r2 (Row)",
    ]:
        assert message in warnings
    assert not db.exercises.list_cards()


@pytest.mark.parametrize("revision", [0, 1])
def test_concurrent_insert_and_refresh(tmp_path: Path, revision: int) -> None:
    db = RehabDatabase(tmp_path / "race.db")
    _seed_paper_and_video(db)
    if revision:
        db.upsert_exercise_card(
            name="Row",
            body_area="arm",
            why_it_helps="Original",
            cues=["Original"],
            demo_videos=[DEMO],
            cited_sources=["PMID:39045713"],
        )
    barrier = Barrier(2)

    def write(cue: str) -> str:
        barrier.wait()
        try:
            db.exercises.upsert_card(
                expected_revision=revision,
                name="Row",
                body_area="arm",
                why_it_helps="Updated",
                cues=[cue],
                demo_videos=[OTHER],
                cited_sources=[],
            )
        except ValueError as exc:
            assert "Stale exercise" in str(exc)
            return ""
        return cue

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(filter(None, pool.map(write, ["First", "Second"])))
    assert len(winners) == 1
    row = db.get_exercise_card("row")
    assert row and row["revision"] == revision + 1 and row["cues"] == winners
    assert row["demo_video_count"] == revision + 1 and row["paper_count"] == revision


def test_refresh_preserves_links_and_rendered_plan(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "plan.db")
    _seed_paper_and_video(db)
    original = db.upsert_exercise_card(
        name="Spanish Squat",
        body_area="knee",
        why_it_helps="Original",
        cues=["Original cue"],
        demo_videos=[DEMO],
        cited_sources=["PMID:39045713"],
    )
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    saved = db.save_plan(
        condition_id=cid,
        title="Fixture",
        understanding_md="Fixture",
        phases=[
            {
                "name": "Phase",
                "exercises": [{"exercise_slug": original["slug"], "prescription": "3x12"}],
            }
        ],
    )
    draft = dict(DRAFT)

    def generate(**kwargs: object) -> str:
        return json.dumps({"cards": [draft]})

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)
    exercises = [{"name": "Spanish Squat", "notes": "Refresh"}]
    for fields in [{"demo_videos": [OTHER]}, {"cues": ["Use PMID:99999999"]}]:
        draft = {**DRAFT, **fields}
        result = json.loads(prepare(exercises=exercises, include_videos=False))
        assert not result["count"] and result["warnings"]
        assert db.get_exercise_card(original["slug"]) == original
    draft = dict(DRAFT)
    assert json.loads(prepare(exercises=exercises, include_videos=False))["curated_count"] == 1
    updated = db.get_exercise_card(original["slug"])
    assert updated and updated["cues"] != original["cues"]
    assert updated["verified_sources"] == original["verified_sources"]
    assert updated["demo_videos"] == original["demo_videos"]
    assert "Original cue" in saved["action_plan_md"]
    assert db.get_plan_by_version(cid, saved["version"]) == saved


def test_reused_cards_keep_ownership_and_conflicting_equipment_is_rejected(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "reuse.db")
    _seed_paper_and_video(db)
    original = db.upsert_exercise_card(
        name="Spanish Squat",
        body_area="knee",
        equipment="band",
        why_it_helps="Original",
        cues=["Original"],
        demo_videos=[DEMO],
    )
    prompts: list[str] = []

    def generate(*, user_prompt: str, **kwargs: object) -> str:
        prompts.append(user_prompt)
        return json.dumps(
            {
                "cards": [
                    {**DRAFT, "request_id": "r2", "equipment": "cable", "demo_videos": [DEMO]},
                    {**DRAFT, "request_id": "r3", "equipment": "band", "cues": ["Use band"]},
                ]
            }
        )

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)
    result = json.loads(
        prepare(
            exercises=[
                {"name": "Spanish Squat", "equipment": "band"},
                {"name": "Spanish Squat", "equipment": "cable"},
                {"name": "Spanish Squat", "equipment": "bench"},
            ],
            include_videos=False,
        )
    )
    assert DEMO not in prompts[0]
    assert result["reused_count"] == 1 and result["curated_count"] == 1
    assert "Equipment does not match" in result["warnings"][0]
    assert db.get_exercise_card(original["slug"]) == original
    cable = db.get_exercise_card("spanish-squat-cable")
    assert cable and not cable["demo_videos"]
    assert db.get_exercise_card("spanish-squat-bench") is None


def test_mismatched_explicit_slug_cannot_overwrite_another_card(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "conflict.db")
    original = db.upsert_exercise_card(
        name="Spanish Squat", body_area="knee", why_it_helps="Original", cues=["Original"]
    )

    def generate(**kwargs: object) -> str:
        return json.dumps({"cards": [{**DRAFT, "name": "Lunge"}]})

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)
    result = json.loads(
        prepare(
            exercises=[{"name": "Lunge", "slug": "spanish-squat", "notes": "Refresh"}],
            include_videos=False,
        )
    )
    assert result["count"] == 0 and "different exercise" in result["warnings"][0]
    assert db.get_exercise_card("spanish-squat") == original
