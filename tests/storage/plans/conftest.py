"""Shared database for plan history and criterion ownership checks."""

from pathlib import Path

import pytest

from rehab_agent.storage.db import RehabDatabase


@pytest.fixture
def db(tmp_path: Path) -> RehabDatabase:
    database = RehabDatabase(tmp_path / "plans.db")
    database.upsert_exercise_card(
        name="Example", body_area="shoulder", why_it_helps="Fixture", cues=["Fixture"]
    )
    database.upsert_condition(diagnosis="Example", body_area="shoulder", doctor_precautions="Hold")
    database.upsert_condition(diagnosis="Other", body_area="ankle")
    for condition_id in (1, 2):
        database.add_checkin(condition_id=condition_id, completed_summary="Recorded")
    return database
