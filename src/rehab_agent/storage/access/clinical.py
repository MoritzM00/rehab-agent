"""Database operations for clinical."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rehab_agent.storage.models import (
    CheckinRecord,
    ConditionDetails,
    ConditionRecord,
    PatientOverviewItem,
    PatientSnapshotItem,
)
from rehab_agent.storage.repos import clinical as clinical_repo

if TYPE_CHECKING:
    from rehab_agent.storage.db import RehabDatabase


@dataclass(frozen=True)
class ClinicalAccess:
    db: RehabDatabase

    def upsert_condition(
        self,
        *,
        diagnosis: str,
        body_area: str,
        side: str | None = None,
        onset_notes: str | None = None,
        doctor_precautions: str | None = None,
        equipment: str | None = None,
        status: str | None = None,
        condition_id: int | None = None,
        append_equipment: bool = False,
    ) -> ConditionRecord:
        """Insert a new condition or update an existing one by ID."""
        with self.db._connect(immediate=True) as conn:
            return clinical_repo.upsert_condition_in_conn(
                conn,
                diagnosis=diagnosis,
                body_area=body_area,
                side=side,
                onset_notes=onset_notes,
                doctor_precautions=doctor_precautions,
                equipment=equipment,
                append_equipment=append_equipment,
                status=status,
                condition_id=condition_id,
            )

    def list_conditions(self, *, include_resolved: bool = False) -> list[ConditionRecord]:
        """List stored conditions, newest updates first."""
        with self.db._connect() as conn:
            return clinical_repo.list_conditions_in_conn(conn, include_resolved=include_resolved)

    def get_condition(self, condition_id: int) -> ConditionRecord | None:
        """Retrieve a condition by ID."""
        with self.db._connect() as conn:
            return clinical_repo.get_condition_in_conn(conn, condition_id)

    def add_checkin(
        self,
        *,
        condition_id: int,
        pain_during: int | None = None,
        pain_24h: int | None = None,
        completed_summary: str = "",
        aggravating_factors: str = "",
        notes: str = "",
    ) -> CheckinRecord:
        """Log a workout or symptom check-in for an existing condition."""
        with self.db._connect(immediate=True) as conn:
            return clinical_repo.add_checkin_in_conn(
                conn,
                condition_id=condition_id,
                pain_during=pain_during,
                pain_24h=pain_24h,
                completed_summary=completed_summary,
                aggravating_factors=aggravating_factors,
                notes=notes,
            )

    def list_checkins(
        self, condition_id: int | None = None, *, limit: int = 10
    ) -> list[CheckinRecord]:
        """List recent check-ins, newest first."""
        with self.db._connect() as conn:
            return clinical_repo.list_checkins_in_conn(conn, condition_id, limit=limit)

    def get_patient_overview(self, *, include_resolved: bool = False) -> list[PatientOverviewItem]:
        """Return a lean Tier-1 index of conditions without full plan markdown blobs."""
        with self.db._connect() as conn:
            return clinical_repo.get_patient_overview_in_conn(
                conn, include_resolved=include_resolved
            )

    def get_condition_details(
        self, condition_id: int, *, recent_checkins: int = 5
    ) -> ConditionDetails | None:
        """Return Tier-2 full details for a single condition (latest plan + recent check-ins)."""
        with self.db._connect() as conn:
            return clinical_repo.get_condition_details_in_conn(
                conn, condition_id, recent_checkins=recent_checkins
            )

    def get_patient_snapshot(
        self,
        *,
        include_resolved: bool = False,
        recent_checkins_per_condition: int = 5,
        target_id: int | None = None,
    ) -> list[PatientSnapshotItem]:
        """Read one consistent snapshot, including a resolved target when requested."""
        with self.db._connect() as conn:
            conn.execute("BEGIN")
            return clinical_repo.get_patient_snapshot_in_conn(
                conn,
                target_id=target_id,
                include_resolved=include_resolved,
                recent_checkins_per_condition=recent_checkins_per_condition,
            )
