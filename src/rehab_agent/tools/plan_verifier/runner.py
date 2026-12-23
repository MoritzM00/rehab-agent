"""Single-turn fast-model runner for pre-commit plan safety and fidelity verification."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from uuid import uuid4

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.audit import AuditAttempt
from rehab_agent.storage.repos.plan import PreparedPlan
from rehab_agent.storage.repos.prescriptions import validate_constraints
from rehab_agent.tools.plan_verifier.prompts import (
    PLAN_VERIFIER_SYSTEM_PROMPT,
    PlanVerificationResult,
    PlanViolation,
    build_plan_verification_prompt,
    parse_plan_verification_output,
)
from rehab_agent.tools.research.pipeline.llm import (
    PipelineTraceEmitter,
    StageLLMCallable,
    create_gemini_stage_llm,
    normalize_stage_response,
)
from rehab_agent.tools.responses import redact_secrets
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.utils.equipment import equipment_set


def run_plan_verification(
    *,
    db: RehabDatabase,
    prepared: PreparedPlan,
    retry_draft_id: int | None = None,
    settings: Settings | None = None,
    stage_llm: StageLLMCallable | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    cancel_signal: threading.Event | None = None,
) -> PlanVerificationResult:
    """Run a fresh-context safety & fidelity audit on a prepared draft plan before saving."""
    if settings is None and stage_llm is None:
        return PlanVerificationResult(status="skipped")

    effective_cancel = (
        cancel_signal
        if cancel_signal is not None
        else (parent_trace_hook.active_cancel_signal if parent_trace_hook is not None else None)
    )

    configured_secrets: tuple[str | None, ...] = (
        (settings.gemini_api_key, settings.youtube_api_key, settings.ncbi_email)
        if settings is not None
        else ()
    )

    context = db.clinical.get_patient_snapshot(
        target_id=prepared.condition_id, recent_checkins_per_condition=3
    )
    precautions = {
        f"precautions:{item['condition']['id']}"
        for item in context
        if item["condition"]["doctor_precautions"].strip()
    }
    has_doctor_precautions = bool(precautions)
    # A patient edit can land between preview and the snapshot used for verification.
    if any("schema_version" in phase for phase in prepared.phases):
        target = next(
            item["condition"]
            for item in context
            if item["condition"]["id"] == prepared.condition_id
        )
        validate_constraints(prepared.phases, equipment_set(target["equipment"]), precautions)

    if retry_draft_id is None:
        draft_id = db.audit_history.freeze(uuid4().hex, prepared, context)
        first_attempt = 1
    else:
        draft_id = retry_draft_id
        first_attempt = db.audit_history.retry_attempt(draft_id, prepared, context)
    model_id = settings.research_model_id if settings and stage_llm is None else "custom"

    def record(attempt: int, status: str, result: PlanVerificationResult | None = None) -> None:
        db.audit_history.record(
            AuditAttempt(
                draft_id=draft_id,
                attempt=attempt,
                model_id=model_id,
                verifier_version="1",
                prompt_version="3",
                status=status,
                critical_violations=tuple(v.to_dict() for v in result.critical_violations)
                if result
                else (),
                warnings=tuple(v.to_dict() for v in result.warnings) if result else (),
            )
        )

    def sanitize(finding: PlanViolation) -> PlanViolation:
        return PlanViolation(
            category=finding.category,
            section_id=redact_secrets(finding.section_id, secrets=configured_secrets),
            exercise_or_section=redact_secrets(
                finding.exercise_or_section, secrets=configured_secrets
            ),
            detail=redact_secrets(finding.detail, secrets=configured_secrets),
            suggested_fix=redact_secrets(finding.suggested_fix, secrets=configured_secrets),
        )

    emitter = PipelineTraceEmitter(parent_trace_hook, agent_name="plan_verifier")
    emitter.start_invocation()
    stop_reason = "end_turn"
    try:
        with emitter.stage(
            "verify_plan",
            {"phase_count": len(prepared.phases), "other_active_conditions": len(context) - 1},
        ) as st:
            prompt = build_plan_verification_prompt(context=context, prepared=prepared)
            active_llm = stage_llm
            for attempt in (first_attempt, first_attempt + 1):
                try:
                    check_cancel_signal(effective_cancel, "Plan verification cancelled by user.")
                    if active_llm is None:
                        assert settings is not None
                        active_llm = create_gemini_stage_llm(
                            settings=settings,
                            cancel_signal=effective_cancel,
                            agent_prefix="plan_verifier",
                            agent_display_name="Plan Safety Verifier",
                        )
                    resp = normalize_stage_response(
                        active_llm(
                            stage="verify_plan",
                            system_prompt=PLAN_VERIFIER_SYSTEM_PROMPT,
                            user_prompt=prompt,
                            temperature=0.1,
                        )
                    )
                    emitter.record_usage(resp.usage)
                    check_cancel_signal(effective_cancel, "Plan verification cancelled by user.")
                except OperationCancelledError:
                    stop_reason = "cancelled"
                    record(attempt, "cancelled")
                    raise OperationCancelledError("Plan verification cancelled by user.") from None
                except Exception:
                    result = _failure(has_doctor_precautions, invalid_response=False)
                else:
                    try:
                        critical, warnings = parse_plan_verification_output(resp.text)
                    except ValueError:
                        if attempt == first_attempt:
                            record(attempt, "invalid_response")
                            continue
                        result = _failure(has_doctor_precautions, invalid_response=True)
                    else:
                        status = "passed_with_warnings" if warnings else "passed"
                        result = PlanVerificationResult(
                            status="rejected" if critical else status,
                            critical_violations=tuple(map(sanitize, critical)),
                            warnings=tuple(map(sanitize, warnings)),
                        )
                if result.error_message:
                    st.status = "error"
                    st.error = result.status
                record(attempt, result.status, result)
                st.result_preview = json.dumps(
                    {
                        "status": result.status,
                        "critical_count": len(result.critical_violations),
                        "warning_count": len(result.warnings),
                    }
                )
                return replace(result, draft_id=draft_id, attempt=attempt)
            raise AssertionError("Missing verification outcome")
    finally:
        emitter.end_invocation(stop_reason=stop_reason)


def _failure(has_precautions: bool, *, invalid_response: bool) -> PlanVerificationResult:
    # Provider exceptions may echo patient details or credentials.
    if invalid_response:
        return PlanVerificationResult(
            status="error_fail_closed",
            error_message="The verifier returned an invalid audit. Plan was not saved.",
        )
    reason = " Active doctor_precautions require verification." if has_precautions else ""
    return PlanVerificationResult(
        status="error_fail_closed",
        unavailable=True,
        error_message=f"Plan verification unavailable.{reason} Draft pending. No plan changed. Retry save_rehab_plan later with the same inputs and retry_draft_id.",
    )
