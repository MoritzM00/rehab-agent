"""Single-turn fast-model runner for pre-commit plan safety and fidelity verification."""

from __future__ import annotations

import json
import threading

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import PatientOverviewItem
from rehab_agent.storage.repos.plan import PreparedPlan
from rehab_agent.tools.plan_verifier.prompts import (
    PLAN_VERIFIER_SYSTEM_PROMPT,
    PlanVerificationResult,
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


def _load_patient_context(
    db: RehabDatabase,
    condition_id: int,
) -> tuple[PatientOverviewItem, list[PatientOverviewItem]]:
    """Load the target condition and all other active/monitoring conditions for cross-condition audit."""
    active_overview = db.get_patient_overview(include_resolved=False)
    target: PatientOverviewItem | None = None
    others: list[PatientOverviewItem] = []

    for item in active_overview:
        if item["condition_id"] == condition_id:
            target = item
        else:
            others.append(item)

    if target is None:
        # Target condition may be marked 'resolved'; fetch from full overview so we never fail lookup.
        full_overview = db.get_patient_overview(include_resolved=True)
        for item in full_overview:
            if item["condition_id"] == condition_id:
                target = item
                break

    if target is None:
        raise ValueError(f"Condition ID {condition_id} not found.")
    return target, others


def run_plan_verification(
    *,
    db: RehabDatabase,
    prepared: PreparedPlan,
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
    check_cancel_signal(effective_cancel, "Plan verification cancelled by user.")

    configured_secrets: tuple[str | None, ...] = (
        (settings.gemini_api_key, settings.youtube_api_key, settings.ncbi_email)
        if settings is not None
        else ()
    )

    target_condition, other_conditions = _load_patient_context(db, prepared.condition_id)
    has_doctor_precautions = bool(target_condition["doctor_precautions"].strip()) or any(
        bool(cond["doctor_precautions"].strip()) for cond in other_conditions
    )

    emitter = PipelineTraceEmitter(parent_trace_hook, agent_name="plan_verifier")
    emitter.start_invocation()
    stop_reason: str | None = "end_turn"

    try:
        active_llm = stage_llm
        if active_llm is None:
            assert settings is not None
            active_llm = create_gemini_stage_llm(
                settings=settings,
                cancel_signal=effective_cancel,
                agent_prefix="plan_verifier",
                agent_display_name="Plan Safety Verifier",
            )

        with emitter.stage(
            "verify_plan",
            {
                "condition_id": prepared.condition_id,
                "phase_count": len(prepared.phases),
                "has_precautions": has_doctor_precautions,
                "other_active_conditions": len(other_conditions),
            },
        ) as st:
            prompt = build_plan_verification_prompt(
                target_condition=target_condition,
                other_active_conditions=other_conditions,
                prepared=prepared,
                recent_checkins={
                    item["condition_id"]: db.list_checkins(item["condition_id"], limit=3)
                    for item in (target_condition, *other_conditions)
                },
            )
            invalid_response = False
            try:
                for attempt in range(2):
                    check_cancel_signal(effective_cancel, "Plan verification cancelled by user.")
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
                    try:
                        critical, warnings = parse_plan_verification_output(resp.text)
                        break
                    except ValueError:
                        invalid_response = True
                        if attempt:
                            raise
            except OperationCancelledError:
                stop_reason = "cancelled"
                raise
            except Exception as exc:
                safe_err = redact_secrets(str(exc), secrets=configured_secrets)
                err_msg = f"Plan safety verification failed ({type(exc).__name__}: {safe_err})"
                if has_doctor_precautions or invalid_response:
                    reason = (
                        "Active doctor_precautions require verification"
                        if has_doctor_precautions
                        else "The verifier returned an invalid audit"
                    )
                    st.status = "error"
                    st.error = err_msg
                    return PlanVerificationResult(
                        status="error_fail_closed",
                        error_message=(
                            f"{err_msg}. {reason}. Plan was not saved. Retry save_rehab_plan once verification is available."
                        ),
                    )
                st.result_preview = json.dumps({"status": "error_fail_open", "error": safe_err})
                return PlanVerificationResult(
                    status="error_fail_open",
                    error_message=(
                        f"{err_msg}. Plan saved because no doctor_precautions are recorded, "
                        "but automated verification could not complete."
                    ),
                )

            if critical:
                st.result_preview = json.dumps(
                    {
                        "status": "rejected",
                        "critical_count": len(critical),
                        "warning_count": len(warnings),
                    }
                )
                return PlanVerificationResult(
                    status="rejected",
                    critical_violations=critical,
                    warnings=warnings,
                )

            result_status = "passed_with_warnings" if warnings else "passed"
            st.result_preview = json.dumps(
                {"status": result_status, "warning_count": len(warnings)}
            )
            return PlanVerificationResult(
                status=result_status,
                warnings=warnings,
            )
    finally:
        emitter.end_invocation(stop_reason=stop_reason)
