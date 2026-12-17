"""Read-only JSON endpoints backing the web UI 'My Rehab' side panel view.

Reads stored conditions, clinician precautions, versioned 2-pillar rehab plans,
and recent check-ins directly from local SQLite without invoking the model or
mutating state.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import TypedDict

from fastapi import APIRouter, HTTPException, Query

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import (
    CheckinRecord,
    ConditionRecord,
    PatientOverviewItem,
    PlanRecord,
    PlanVersionSummary,
)

logger = logging.getLogger(__name__)

_STORAGE_ERROR_DETAIL = "Failed to read local rehab storage. Check server logs for details."
_STATUS_RANK: dict[str, int] = {"active": 0, "monitoring": 1, "resolved": 2}


class RehabConditionDetailView(TypedDict):
    """Read-only payload for a single condition's My Rehab view.

    `recent_checkins` is ordered newest-first as returned by SQLite (up to `checkin_limit`).
    `plan_history` is ordered newest version first.
    """

    condition: ConditionRecord
    plan: PlanRecord | None
    plan_history: list[PlanVersionSummary]
    recent_checkins: list[CheckinRecord]


class _PlanVersionNotFoundError(Exception):
    """Internal signal raised when a requested plan_version does not exist."""


def create_rehab_router(*, db: RehabDatabase) -> APIRouter:
    """Create the read-only `/api/rehab` router for the My Rehab side panel."""
    router = APIRouter(prefix="/api/rehab")

    def _list_overview() -> list[PatientOverviewItem]:
        # `get_patient_overview` already orders by `updated_at DESC, id DESC`;
        # Python's Timsort is stable, so sorting by status rank preserves recency within each group.
        items = db.get_patient_overview(include_resolved=True)
        return sorted(items, key=lambda item: _STATUS_RANK.get(item["status"], 3))

    def _read_condition(
        condition_id: int,
        plan_version: int | None,
        checkin_limit: int,
    ) -> RehabConditionDetailView | None:
        details = db.get_condition_details(condition_id, recent_checkins=checkin_limit)
        if details is None:
            return None

        if plan_version is not None:
            plan = db.get_plan_by_version(condition_id, plan_version)
            if plan is None:
                raise _PlanVersionNotFoundError(
                    f"Plan version {plan_version} not found for condition {condition_id}."
                )
        else:
            plan = details["latest_plan"]

        return {
            "condition": details["condition"],
            "plan": plan,
            "plan_history": details["plan_history"],
            "recent_checkins": details["recent_checkins"],
        }

    @router.get("/overview")
    async def get_overview() -> dict[str, object]:
        try:
            conditions = await asyncio.to_thread(_list_overview)
        except sqlite3.Error as exc:
            logger.exception("Failed to read rehab overview")
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc
        return {"conditions": conditions}

    @router.get("/conditions/{condition_id}")
    async def get_condition(
        condition_id: int,
        plan_version: int | None = Query(default=None, ge=1),
        checkin_limit: int = Query(default=30, ge=1, le=60),
    ) -> dict[str, object]:
        try:
            payload = await asyncio.to_thread(
                _read_condition, condition_id, plan_version, checkin_limit
            )
        except _PlanVersionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except sqlite3.Error as exc:
            logger.exception("Failed to read rehab condition %r", condition_id)
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc
        if payload is None:
            raise HTTPException(status_code=404, detail=f"Condition {condition_id} not found.")
        return dict(payload)

    return router
