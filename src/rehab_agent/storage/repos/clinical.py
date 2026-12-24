"""SQLite persistence for conditions, check-ins, and progressive-disclosure patient views."""

from __future__ import annotations

import sqlite3
from typing import cast

from rehab_agent.storage.fts import parse_str_list
from rehab_agent.storage.models import (
    CheckinRecord,
    ConditionDetails,
    ConditionRecord,
    LastCheckinSummary,
    PatientOverviewItem,
    PatientSnapshotItem,
    PlanOverviewSummary,
    PlanVersionSummary,
)
from rehab_agent.storage.repos.plan import get_latest_plan_in_conn, require_condition
from rehab_agent.utils.equipment import merge_equipment
from rehab_agent.utils.time import utc_now

VALID_CONDITION_SIDES: frozenset[str] = frozenset({"left", "right", "bilateral", "unspecified"})
VALID_CONDITION_STATUSES: frozenset[str] = frozenset({"active", "monitoring", "resolved"})


def _validate_side_and_status(
    side: str, status: str, raw_side: str | None, raw_status: str | None
) -> None:
    if side not in VALID_CONDITION_SIDES:
        allowed = ", ".join(sorted(VALID_CONDITION_SIDES))
        raise ValueError(f"Invalid side '{raw_side}'. Allowed values: {allowed}.")
    if status not in VALID_CONDITION_STATUSES:
        allowed = ", ".join(sorted(VALID_CONDITION_STATUSES))
        raise ValueError(f"Invalid status '{raw_status}'. Allowed values: {allowed}.")


def upsert_condition_in_conn(
    conn: sqlite3.Connection,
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
    """Insert a new condition or update an existing one while preserving omitted fields."""
    clean_diagnosis = diagnosis.strip()
    if not clean_diagnosis:
        raise ValueError("diagnosis cannot be empty.")
    clean_body_area = body_area.strip()
    if not clean_body_area:
        raise ValueError("body_area cannot be empty.")

    now = utc_now()
    if condition_id is not None:
        existing_row = conn.execute(
            "SELECT * FROM conditions WHERE id = ?",
            (condition_id,),
        ).fetchone()
        if existing_row is None:
            raise ValueError(f"Condition ID {condition_id} not found.")
        clean_side = (
            side.strip().lower() if side is not None and side.strip() else str(existing_row["side"])
        )
        clean_status = (
            status.strip().lower()
            if status is not None and status.strip()
            else str(existing_row["status"])
        )
        _validate_side_and_status(clean_side, clean_status, side, status)

        clean_onset = (
            onset_notes.strip() if onset_notes is not None else str(existing_row["onset_notes"])
        )
        clean_precautions = (
            doctor_precautions.strip()
            if doctor_precautions is not None and doctor_precautions.strip()
            else str(existing_row["doctor_precautions"])
        )
        clean_equipment = str(existing_row["equipment"])
        if equipment is not None:
            clean_equipment = (
                merge_equipment(clean_equipment, equipment)
                if append_equipment
                else equipment.strip()
            )
        conn.execute(
            """
            UPDATE conditions
            SET diagnosis = ?,
                body_area = ?,
                side = ?,
                onset_notes = ?,
                doctor_precautions = ?,
                equipment = ?,
                status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                clean_diagnosis,
                clean_body_area,
                clean_side,
                clean_onset,
                clean_precautions,
                clean_equipment,
                clean_status,
                now,
                condition_id,
            ),
        )
        row_id = condition_id
    else:
        clean_side = (side.strip().lower() if side is not None else "") or "unspecified"
        clean_status = (status.strip().lower() if status is not None else "") or "active"
        _validate_side_and_status(clean_side, clean_status, side, status)

        cursor = conn.execute(
            """
            INSERT INTO conditions (
                diagnosis, body_area, side, onset_notes,
                doctor_precautions, equipment, status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_diagnosis,
                clean_body_area,
                clean_side,
                (onset_notes or "").strip(),
                (doctor_precautions or "").strip(),
                (equipment or "").strip(),
                clean_status,
                now,
                now,
            ),
        )
        assert cursor.lastrowid is not None
        row_id = int(cursor.lastrowid)

    row = conn.execute("SELECT * FROM conditions WHERE id = ?", (row_id,)).fetchone()
    return cast(ConditionRecord, dict(row))


def list_conditions_in_conn(
    conn: sqlite3.Connection,
    *,
    include_resolved: bool = False,
) -> list[ConditionRecord]:
    """List stored conditions, newest updates first."""
    if include_resolved:
        rows = conn.execute("SELECT * FROM conditions ORDER BY updated_at DESC, id DESC").fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM conditions
            WHERE status != 'resolved'
            ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
    return [cast(ConditionRecord, dict(r)) for r in rows]


def get_condition_in_conn(
    conn: sqlite3.Connection,
    condition_id: int,
) -> ConditionRecord | None:
    """Fetch a single condition by ID."""
    row = conn.execute("SELECT * FROM conditions WHERE id = ?", (condition_id,)).fetchone()
    return cast(ConditionRecord, dict(row)) if row else None


def add_checkin_in_conn(
    conn: sqlite3.Connection,
    *,
    condition_id: int,
    pain_during: int | None = None,
    pain_24h: int | None = None,
    completed_summary: str = "",
    aggravating_factors: str = "",
    notes: str = "",
) -> CheckinRecord:
    """Log a workout or symptom check-in for an existing condition."""
    for label, score in (("pain_during", pain_during), ("pain_24h", pain_24h)):
        if score is not None and (
            isinstance(score, bool) or not isinstance(score, int) or not (0 <= score <= 10)
        ):
            raise ValueError(f"{label} must be an integer between 0 and 10 (got {score}).")

    now = utc_now()
    require_condition(conn, condition_id)

    cursor = conn.execute(
        """
        INSERT INTO checkins (
            condition_id, pain_during, pain_24h,
            completed_summary, aggravating_factors, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            condition_id,
            pain_during,
            pain_24h,
            completed_summary.strip(),
            aggravating_factors.strip(),
            notes.strip(),
            now,
        ),
    )
    conn.execute("UPDATE conditions SET updated_at = ? WHERE id = ?", (now, condition_id))
    assert cursor.lastrowid is not None
    row = conn.execute("SELECT * FROM checkins WHERE id = ?", (int(cursor.lastrowid),)).fetchone()
    return cast(CheckinRecord, dict(row))


def list_checkins_in_conn(
    conn: sqlite3.Connection,
    condition_id: int | None = None,
    *,
    limit: int = 10,
) -> list[CheckinRecord]:
    """List recent check-ins, clamping limit to >= 1."""
    clamped_limit = max(1, int(limit))
    if condition_id is not None:
        query = "SELECT * FROM checkins WHERE condition_id = ? ORDER BY created_at DESC, id DESC LIMIT ?"
        params: tuple[int, ...] = (condition_id, clamped_limit)
    else:
        query = "SELECT * FROM checkins ORDER BY created_at DESC, id DESC LIMIT ?"
        params = (clamped_limit,)
    return [cast(CheckinRecord, dict(r)) for r in conn.execute(query, params).fetchall()]


def get_patient_overview_in_conn(
    conn: sqlite3.Connection,
    *,
    include_resolved: bool = False,
) -> list[PatientOverviewItem]:
    """Return a lean Tier-1 index of conditions without full plan markdown blobs."""
    overview: list[PatientOverviewItem] = []
    conditions = list_conditions_in_conn(conn, include_resolved=include_resolved)
    for cond in conditions:
        cid = int(cond["id"])
        plan_row = conn.execute(
            """
            SELECT id, version, title, cited_sources_json, created_at
            FROM plans
            WHERE condition_id = ?
            ORDER BY version DESC, id DESC
            LIMIT 1
            """,
            (cid,),
        ).fetchone()
        plan_summary: PlanOverviewSummary | None = None
        if plan_row is not None:
            cited = parse_str_list(plan_row["cited_sources_json"])
            plan_summary = {
                "id": int(plan_row["id"]),
                "version": int(plan_row["version"]),
                "title": str(plan_row["title"]),
                "cited_source_count": len(cited),
                "created_at": str(plan_row["created_at"]),
            }

        checkin_row = conn.execute(
            """
            SELECT created_at, pain_during, pain_24h, aggravating_factors
            FROM checkins
            WHERE condition_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (cid,),
        ).fetchone()
        last_checkin = (
            cast(LastCheckinSummary, dict(checkin_row)) if checkin_row is not None else None
        )

        overview.append(
            {
                "condition_id": cid,
                "diagnosis": cond["diagnosis"],
                "body_area": cond["body_area"],
                "side": cond["side"],
                "status": cond["status"],
                "doctor_precautions": cond["doctor_precautions"],
                "equipment": cond["equipment"],
                "onset_notes": cond["onset_notes"],
                "updated_at": cond["updated_at"],
                "latest_plan": plan_summary,
                "last_checkin": last_checkin,
            }
        )
    return overview


def get_condition_details_in_conn(
    conn: sqlite3.Connection,
    condition_id: int,
    *,
    recent_checkins: int = 5,
) -> ConditionDetails | None:
    """Return Tier-2 full details for a single condition."""
    cond_row = conn.execute("SELECT * FROM conditions WHERE id = ?", (condition_id,)).fetchone()
    if cond_row is None:
        return None

    history_rows = conn.execute(
        """
        SELECT id, version, title, created_at, audit_status, state
        FROM plan_versions
        WHERE condition_id = ?
        ORDER BY version DESC, id DESC
        """,
        (condition_id,),
    ).fetchall()

    return {
        "condition": cast(ConditionRecord, dict(cond_row)),
        "latest_plan": get_latest_plan_in_conn(conn, condition_id),
        "plan_history": [cast(PlanVersionSummary, dict(r)) for r in history_rows],
        "recent_checkins": list_checkins_in_conn(conn, condition_id, limit=max(1, recent_checkins)),
    }


def get_patient_snapshot_in_conn(
    conn: sqlite3.Connection,
    *,
    include_resolved: bool = False,
    recent_checkins_per_condition: int = 5,
    target_id: int | None = None,
) -> list[PatientSnapshotItem]:
    """Return conditions enriched with their latest plan and recent check-ins."""
    conditions = list_conditions_in_conn(conn, include_resolved=include_resolved)
    if target_id is not None and not any(c["id"] == target_id for c in conditions):
        target = get_condition_in_conn(conn, target_id)
        if target is None:
            raise ValueError(f"Condition ID {target_id} not found.")
        conditions.append(target)
    return [
        {
            "condition": cond,
            "latest_plan": get_latest_plan_in_conn(conn, int(cond["id"])),
            "recent_checkins": list_checkins_in_conn(
                conn, int(cond["id"]), limit=recent_checkins_per_condition
            ),
        }
        for cond in conditions
    ]
