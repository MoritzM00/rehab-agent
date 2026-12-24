"""Database operations for plans."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from rehab_agent.storage.models import (
    PlanRecord,
)
from rehab_agent.storage.repos import plan as plan_repo
from rehab_agent.storage.repos.plan import PlanInputs, PreparedPlan
from rehab_agent.storage.repos.revisions import PlanComparison, diff_plans

if TYPE_CHECKING:
    from rehab_agent.storage.db import RehabDatabase


@dataclass(frozen=True)
class PlansAccess:
    db: RehabDatabase

    def hold_for_equipment(self, inputs: PlanInputs) -> str:
        """Keep only the latest unverified proposal for this condition."""
        token = uuid4().hex
        with self.db._connect(immediate=True) as conn:
            conn.execute(
                """INSERT INTO plan_clarifications (condition_id, token, inputs_json)
                   VALUES (?, ?, ?) ON CONFLICT(condition_id) DO UPDATE SET
                   token=excluded.token, inputs_json=excluded.inputs_json""",
                (inputs["condition_id"], token, json.dumps(inputs)),
            )
        return token

    def clarification(self, condition_id: int, token: str) -> PlanInputs | None:
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT inputs_json FROM plan_clarifications WHERE condition_id=? AND token=?",
                (condition_id, token),
            ).fetchone()
        return json.loads(row["inputs_json"]) if row else None

    def claim_clarification(self, condition_id: int, token: str) -> None:
        """Allow only one concurrent resume to proceed to verification."""
        with self.db._connect(immediate=True) as conn:
            deleted = conn.execute(
                "DELETE FROM plan_clarifications WHERE condition_id=? AND token=?",
                (condition_id, token),
            )
            if not deleted.rowcount:
                raise ValueError("Unknown or expired plan clarification.")

    def preview(
        self,
        *,
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str = "",
        phases: Sequence[Mapping[str, object]] | None = None,
        cited_sources: list[str] | None = None,
        require_verified_sources: bool = False,
    ) -> PreparedPlan:
        """Validate, render, and resolve citations for a draft plan without writing to SQLite."""
        with self.db._connect() as conn:
            conn.execute("BEGIN")
            return plan_repo.prepare_plan_for_save_in_conn(
                conn,
                condition_id=condition_id,
                title=title,
                understanding_md=understanding_md,
                action_plan_md=action_plan_md,
                phases=phases,
                cited_sources=cited_sources,
                require_verified_sources=require_verified_sources,
            )

    def save(
        self,
        *,
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str = "",
        phases: Sequence[Mapping[str, object]] | None = None,
        cited_sources: list[str] | None = None,
        require_verified_sources: bool = False,
    ) -> PlanRecord:
        """Save a new versioned 2-pillar rehab plan for a condition."""
        with self.db._connect(immediate=True) as conn:
            return plan_repo.save_plan_in_conn(
                conn,
                condition_id=condition_id,
                title=title,
                understanding_md=understanding_md,
                action_plan_md=action_plan_md,
                phases=phases,
                cited_sources=cited_sources,
                require_verified_sources=require_verified_sources,
            )

    def get_latest(self, condition_id: int) -> PlanRecord | None:
        """Return the latest versioned plan for a condition."""
        with self.db._connect() as conn:
            return plan_repo.get_latest_plan_in_conn(conn, condition_id)

    def get_by_version(self, condition_id: int, version: int) -> PlanRecord | None:
        """Return a specific versioned plan for a condition."""
        with self.db._connect() as conn:
            return plan_repo.get_plan_by_version_in_conn(conn, condition_id, version)

    def compare_versions(
        self, condition_id: int, previous_version: int, proposed_version: int
    ) -> PlanComparison:
        """Read both versions in one snapshot and report prescription differences."""
        with self.db._connect() as conn:
            conn.execute("BEGIN")
            previous = plan_repo.get_plan_by_version_in_conn(conn, condition_id, previous_version)
            proposed = plan_repo.get_plan_by_version_in_conn(conn, condition_id, proposed_version)
            if previous is None or proposed is None:
                raise ValueError("Both plan versions must exist for this condition.")
            return diff_plans(previous, proposed)

    def list_plans(self, condition_id: int | None = None) -> list[PlanRecord]:
        """List saved plans for one condition or all conditions."""
        with self.db._connect() as conn:
            return plan_repo.list_plans_in_conn(conn, condition_id)
