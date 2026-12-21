"""Domain accessors and the original database methods share storage and transactions."""

import sqlite3
from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase


def test_clinical_and_plan_calls_interoperate(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    assert db.clinical.get_condition(1) is None
    condition = db.upsert_condition(diagnosis="Test", body_area="shoulder")
    cid = condition["id"]
    assert db.clinical.get_condition(cid) == condition
    checkin = db.clinical.add_checkin(condition_id=cid, pain_during=2)
    assert db.list_checkins(cid) == [checkin]

    assert db.plans.get_latest(cid) is None
    first = db.plans.save(
        condition_id=cid, title="First", understanding_md="Background", action_plan_md="Step"
    )
    assert db.get_latest_plan(cid) == first
    second = db.save_plan(
        condition_id=cid, title="Second", understanding_md="Background", action_plan_md="Update"
    )
    assert db.plans.get_by_version(cid, 1) == {**first, "state": "superseded"}
    assert db.plans.get_latest(cid) == second


def test_cached_evidence_and_exercise_cards(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    assert db.papers.get_cached(pmid="32456789") is None
    db.papers.cache(
        {
            "pmid": "32456789",
            "doi": "10.1000/test",
            "title": "Sample",
            "authors": "Smith J",
            "journal": "Test",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Sample abstract",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    cached = db.get_cached_paper(pmid="32456789")
    assert cached is not None
    assert db.papers.get_cached(doi="10.1000/test") == cached
    card = db.upsert_exercise_card(
        name="Wall Slide",
        body_area="shoulder",
        why_it_helps="Mobility",
        cues=["Move slowly"],
        cited_sources=["PMID:32456789"],
    )
    assert db.exercises.get_card(card["slug"]) == card
    assert db.exercises.delete_card(card["slug"])
    assert db.get_exercise_card(card["slug"]) is None


def test_failed_plan_write_rolls_back_insert(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    cid = db.clinical.upsert_condition(diagnosis="Test", body_area="shoulder")["id"]
    with db._connect() as conn:
        conn.execute("""
            CREATE TRIGGER reject_update BEFORE UPDATE ON conditions
            BEGIN SELECT RAISE(ABORT, 'update failed'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="update failed"):
        db.plans.save(
            condition_id=cid, title="First", understanding_md="Background", action_plan_md="Step"
        )
    assert db.list_plans(cid) == []
