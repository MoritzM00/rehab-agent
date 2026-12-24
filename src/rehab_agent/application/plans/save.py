"""Coordinate plan submission without constructing a Strands tool."""

from __future__ import annotations

from dataclasses import dataclass

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PlanRecord
from rehab_agent.storage.repos.audit import STALE_VERIFICATION_INPUTS
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.storage.repos.prescriptions import MissingEquipment
from rehab_agent.tools.plan_verifier import PlanVerificationResult, run_plan_verification
from rehab_agent.tools.plan_verifier.repair import PlanRepairs
from rehab_agent.tools.research.pipeline.llm import StageLLMCallable
from rehab_agent.tracing import SimpleTraceHook


@dataclass(frozen=True)
class ResumePlan:
    condition_id: int
    clarification_id: str


@dataclass(frozen=True)
class SavedPlan:
    plan: PlanRecord
    prior_plan: PlanRecord | None
    verification: PlanVerificationResult | None


@dataclass(frozen=True)
class SubmissionNotice:
    status: str
    details: dict[str, object]


def submit_plan(
    db: RehabDatabase,
    inputs: PlanInputs | ResumePlan,
    *,
    request: PlanRepairs,
    settings: Settings | None,
    stage_llm: StageLLMCallable | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    retry_draft_id: int | None = None,
) -> SavedPlan | SubmissionNotice:
    """Reuse one repair budget per request. Legacy saves are available only before verification starts."""
    condition_id = inputs.condition_id if isinstance(inputs, ResumePlan) else inputs["condition_id"]
    clarification_id: str | None = None
    if not isinstance(condition_id, int) or isinstance(condition_id, bool):
        return _error("Provide an integer condition_id.")
    verification: PlanVerificationResult | None = None
    with request.lock:
        if isinstance(inputs, ResumePlan):
            clarification_id = inputs.clarification_id
            if retry_draft_id is not None or (settings is None and stage_llm is None):
                return _error("Resume requires verification and cannot retry an audit.")
            stored = db.plans.clarification(condition_id, clarification_id)
            if stored is None:
                return _error("Unknown or expired plan clarification.")
            inputs = stored
        try:
            if settings is None and stage_llm is None:
                if retry_draft_id is not None:
                    return _error("Retry requires a configured verifier.")
                if request.verification_required:
                    return _error("Verification cannot be disabled during a request.")
                prior_plan = db.get_latest_plan(condition_id)
                plan = db.save_plan(**inputs, require_verified_sources=True)
            else:
                request.begin(condition_id, retry_draft_id)
                if retry_draft_id is not None:
                    existing = db.audit_history.activation(retry_draft_id, condition_id)
                    if existing:
                        return _notice(
                            "already_activated",
                            plan_id=existing[0],
                            state=existing[1],
                            draft_id=retry_draft_id,
                        )
                prepared = db.preview_plan_for_save(**inputs, require_verified_sources=True)
                if retry_draft_id is None:
                    request.validate_revision(prepared, inputs)
                if clarification_id is not None:
                    db.plans.claim_clarification(condition_id, clarification_id)
                    clarification_id = None
                verification = run_plan_verification(
                    db=db,
                    prepared=prepared,
                    settings=settings,
                    stage_llm=stage_llm,
                    parent_trace_hook=parent_trace_hook,
                    retry_draft_id=retry_draft_id,
                )
                if verification.unavailable:
                    if condition_id in request.rejected:
                        request.rejected[condition_id].pending_id = verification.draft_id
                    return _notice(
                        "pending",
                        draft_id=verification.draft_id,
                        error=verification.error_message,
                    )
                if verification.status == "rejected":
                    return SubmissionNotice(
                        "rejected", request.reject(prepared, inputs, verification)
                    )
                if verification.should_block or verification.draft_id is None:
                    return _error(verification.error_message or "Plan verification incomplete.")
                prior_plan = db.get_latest_plan(condition_id)
                check_cancel_signal(
                    parent_trace_hook.active_cancel_signal if parent_trace_hook else None
                )
                plan = db.audit_history.activate(
                    verification.draft_id, verification.attempt, inputs
                )
                request.rejected.pop(condition_id, None)
        except OperationCancelledError:
            request.cancelled = True
            return _error("Plan verification cancelled by user.")
        except MissingEquipment as exc:
            if retry_draft_id is not None:
                return _error(STALE_VERIFICATION_INPUTS)
            return _notice(
                "needs_clarification",
                reason="missing_equipment",
                next_action="ask_patient",
                condition_id=condition_id,
                missing_equipment=exc.items,
                clarification_id=clarification_id or db.plans.hold_for_equipment(inputs),
            )
        except ValueError as exc:
            return _error(str(exc))

    return SavedPlan(plan, prior_plan, verification)


def _error(message: str) -> SubmissionNotice:
    return SubmissionNotice("error", {"error": message})


def _notice(status: str, **details: object) -> SubmissionNotice:
    return SubmissionNotice(status, details)
