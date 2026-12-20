"""Append-only verification history. Patient context contributes only to the digest."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from rehab_agent.storage.models import PatientSnapshotItem
from rehab_agent.storage.repos.plan import PreparedPlan
from rehab_agent.utils.time import utc_now

if TYPE_CHECKING:
    from rehab_agent.storage.db import RehabDatabase


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class AuditAttempt:
    draft_id: int
    attempt: int
    model_id: str
    verifier_version: str
    prompt_version: str
    status: str
    critical_violations: tuple[dict[str, str], ...] = ()
    warnings: tuple[dict[str, str], ...] = ()


class AuditHistory:
    def __init__(self, db: RehabDatabase) -> None:
        self.db = db

    def freeze(
        self, request_id: str, plan: PreparedPlan, context: list[PatientSnapshotItem]
    ) -> int:
        """Replay the same request safely, rejecting a changed draft or patient snapshot."""
        inputs = _canonical({"plan": asdict(plan), "context": context})
        fingerprint = hashlib.sha256(inputs.encode()).hexdigest()
        with self.db._connect(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO plan_drafts (
                    request_id, condition_id, title, understanding_md, action_plan_md,
                    phases_json, cited_sources_json, paper_entries_json, video_ids_json,
                    input_fingerprint, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO NOTHING
                """,
                (
                    request_id,
                    plan.condition_id,
                    plan.title,
                    plan.understanding_md,
                    plan.action_plan_md,
                    _canonical(plan.phases),
                    _canonical(plan.stored_sources),
                    _canonical(plan.paper_entries),
                    _canonical(plan.video_ids),
                    fingerprint,
                    utc_now(),
                ),
            )
            row = conn.execute(
                "SELECT id, input_fingerprint FROM plan_drafts WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row["input_fingerprint"] != fingerprint:
                raise ValueError("Request already has different verification inputs.")
            return int(row["id"])

    def record(self, audit: AuditAttempt) -> None:
        """Identical retries are harmless. Never replace a previous outcome."""
        values = (
            audit.model_id,
            audit.verifier_version,
            audit.prompt_version,
            audit.status,
            _canonical(audit.critical_violations),
            _canonical(audit.warnings),
        )
        key = (audit.draft_id, audit.attempt)
        with self.db._connect(immediate=True) as conn:
            previous = conn.execute(
                """SELECT model_id, verifier_version, prompt_version, status,
                          critical_violations_json, warnings_json
                   FROM plan_audits WHERE draft_id = ? AND attempt = ?""",
                key,
            ).fetchone()
            if previous is not None:
                if tuple(previous) != values:
                    raise ValueError("Attempt already has a different audit.")
                return
            conn.execute(
                """INSERT INTO plan_audits (
                    draft_id, attempt, model_id, verifier_version, prompt_version, status,
                    critical_violations_json, warnings_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*key, *values, utc_now()),
            )
