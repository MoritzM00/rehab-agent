"""Plan lifecycle compatibility with unlinked verification history."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PlanRecord
from rehab_agent.storage.repos.audit import AuditAttempt
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.storage.schema import SCHEMA_VERSION


def test_v10_matching_pass_does_not_imply_activation(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    db = RehabDatabase(path)
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    prepared = db.preview_plan_for_save(
        condition_id=cid, title="Original", understanding_md="Context", action_plan_md="Previous"
    )
    draft = db.audit_history.freeze("legacy", prepared, db.get_patient_snapshot())
    db.audit_history.record(AuditAttempt(draft, 1, "custom", "1", "1", "passed"))
    original = db.save_plan(
        condition_id=cid, title="Original", understanding_md="Context", action_plan_md="Previous"
    )
    with db._connect(immediate=True) as conn:
        conn.execute("DROP VIEW draft_states")
        conn.execute("DROP VIEW plan_versions")
        conn.execute("DROP TABLE plan_activations")
        conn.execute("PRAGMA user_version = 10")

    for iteration in range(2):
        reopened = RehabDatabase(path)
        assert reopened.get_schema_version() == SCHEMA_VERSION
        assert reopened.get_latest_plan(cid) == original
        assert original["audit_status"] == "unknown"
        assert reopened.audit_history.activation(draft, cid) is None
        with reopened._connect(immediate=True) as conn:
            assert conn.execute("SELECT status FROM plan_audits").fetchone()[0] == "passed"
            if iteration == 0:
                conn.execute("PRAGMA user_version = 10")


def test_concurrent_activation_replays_original_version(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "replay.db")
    cid = db.upsert_condition(diagnosis="Fixture", body_area="knee")["id"]
    inputs: PlanInputs = dict(
        condition_id=cid,
        title="Reviewed",
        understanding_md="Context",
        action_plan_md="Previous",
        phases=None,
        cited_sources=None,
    )
    history = db.audit_history
    draft = history.freeze("one", db.preview_plan_for_save(**inputs), db.get_patient_snapshot())
    history.record(AuditAttempt(draft, 1, "custom", "1", "1", "passed"))
    start = Barrier(2)

    def activate() -> PlanRecord:
        start.wait(timeout=5)
        return history.activate(draft, 1, inputs)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(activate) for _ in range(2)]
        first, replay = [future.result() for future in futures]
    assert first == replay
    assert db.list_plans(cid) == [first]
    replacement = db.save_plan(**inputs)
    older = history.activate(draft, 1, inputs)
    assert older == {**first, "state": "superseded"}
    assert db.get_latest_plan(cid) == replacement
    with pytest.raises(ValueError, match="passing audit"):
        history.activate(draft, 2, inputs)
