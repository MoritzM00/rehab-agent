"""Strands tools for reading and writing durable local rehab memory (SQLite)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.repos.plan import PlanInputs
from rehab_agent.tools.plan_verifier.repair import PlanRepairs
from rehab_agent.tools.research.pipeline.llm import StageLLMCallable
from rehab_agent.tools.responses import tool_error, tool_json
from rehab_agent.tracing import SimpleTraceHook

if TYPE_CHECKING:
    from rehab_agent.application.plans.save import SavedPlan


def create_memory_tools(
    db: RehabDatabase,
    *,
    settings: Settings | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    repairs: PlanRepairs | None = None,
    stage_llm: StageLLMCallable | None = None,
) -> list[DecoratedFunctionTool[..., str]]:
    """Build Strands @tool functions bound to the given local RehabDatabase."""

    # The tools package re-exports this factory while the workflow imports the verifier.
    from rehab_agent.application.plans.save import ResumePlan, SubmissionNotice, submit_plan

    request = repairs or PlanRepairs()

    @tool
    def get_patient_overview(include_resolved: bool = False) -> str:
        """Retrieve a compact Tier-1 index of the user's saved diagnoses, precautions, and latest activity.

        Call this at the start of a session to see all active conditions, doctor precautions,
        available equipment, latest plan titles, and last check-in pain scores without loading
        full plan prose. Use `get_condition_details` to pull the full plan and recent check-ins
        only for the specific condition being discussed.

        Args:
            include_resolved: If True, also include conditions marked as resolved.

        Returns:
            A compact JSON overview of stored conditions.
        """
        overview = db.get_patient_overview(include_resolved=include_resolved)
        if not overview:
            return tool_json(
                "empty",
                message="No conditions or history saved yet in local memory.",
                conditions=[],
            )
        return tool_json("ok", conditions=overview)

    @tool
    def get_condition_details(condition_id: int, recent_checkins: int = 5) -> str:
        """Retrieve Tier-2 full details for one specific condition (latest plan, verified sources, recent check-ins).

        Call this only for the condition currently being discussed or adjusted, after reviewing
        `get_patient_overview`.

        Args:
            condition_id: The integer ID of the condition from `get_patient_overview` or `save_condition`.
            recent_checkins: Maximum number of recent check-ins to include (clamped between 1 and 20).

        Returns:
            JSON object with full condition fields, latest plan (with verified source links),
            compact plan version history, and recent check-ins.
        """
        limit = max(1, min(int(recent_checkins), 20))
        details = db.get_condition_details(condition_id, recent_checkins=limit)
        if details is None:
            return tool_json("not_found", error=f"Condition ID {condition_id} not found.")
        return tool_json("ok", **details)

    @tool
    def compare_plan_versions(
        condition_id: int, previous_version: int, proposed_version: int
    ) -> str:
        """Compare two saved versions by prescription ID without modifying the plan.

        Args:
            condition_id: The condition whose history was returned by get_condition_details.
            previous_version: Version number to use as the baseline.
            proposed_version: Version number to compare against the baseline.

        Returns:
            Added, retained, removed and changed prescriptions, with before and after values.
            Do not infer identity or dose changes when attribution is unavailable.
        """
        try:
            comparison = db.plans.compare_versions(condition_id, previous_version, proposed_version)
        except ValueError as exc:
            return tool_error(str(exc))
        return tool_json("unavailable" if comparison["unavailable_reason"] else "ok", **comparison)

    @tool
    def save_condition(
        diagnosis: str,
        body_area: str,
        side: str | None = None,
        onset_notes: str | None = None,
        doctor_precautions: str | None = None,
        equipment: str | None = None,
        status: str | None = None,
        condition_id: int | None = None,
        replace_equipment: bool = False,
    ) -> str:
        """Save a new doctor-diagnosed condition or update an existing one in local SQLite memory.

        Do not include personally identifying information (name, DOB, clinician name).
        When updating an existing `condition_id`, any optional field omitted (`None`) preserves
        its existing stored value (e.g., `doctor_precautions` is never accidentally wiped).

        Args:
            diagnosis: The formal diagnosis from a medical doctor or physiotherapist (e.g., "supraspinatus tendinopathy").
            body_area: Primary anatomical region (e.g., "shoulder", "hip", "knee", "lumbar spine").
            side: Affected side: "left", "right", "bilateral", or "unspecified" (defaults to "unspecified" on create; preserves existing on update when omitted).
            onset_notes: Duration, triggers, or relevant clinical history (anonymized).
            doctor_precautions: Specific movements, loads, or contraindications advised by the clinician.
            equipment: Comma-separated equipment confirmed by the patient. Updates add to existing equipment.
            replace_equipment: Set true only for confirmed corrections or removals. Supply the complete remaining list or an empty string to clear it.
            status: Condition status: "active", "monitoring", or "resolved" (defaults to "active" on create; preserves existing on update when omitted).
            condition_id: Optional existing condition ID to update instead of creating a new record.

        Returns:
            JSON representation of the saved condition record including its ID.
        """
        try:
            saved = db.clinical.upsert_condition(
                diagnosis=diagnosis,
                body_area=body_area,
                side=side,
                onset_notes=onset_notes,
                doctor_precautions=doctor_precautions,
                equipment=equipment,
                append_equipment=not replace_equipment,
                status=status,
                condition_id=condition_id,
            )
            return tool_json("saved", condition=saved)
        except ValueError as exc:
            return tool_error(str(exc))

    @tool
    def save_rehab_plan(
        condition_id: int,
        title: str | None = None,
        understanding_md: str | None = None,
        action_plan_md: str = "",
        phases: list[dict[str, object]] | None = None,
        cited_sources: list[str] | None = None,
        retry_draft_id: int | None = None,
        clarification_id: str | None = None,
    ) -> str:
        """Save a versioned, personalized 2-pillar rehab plan for a stored condition.

        Prefer passing structured `phases` referencing saved Exercise Card slugs (`exercise_slug`)
        instead of hand-writing `action_plan_md`. When `phases` is provided, every `exercise_slug`
        is strictly verified against local `exercise_cards`, Pillar 2 Markdown (`action_plan_md`)
        is rendered deterministically from the cards and your prescriptions, and each referenced
        card's verified papers and demo videos are automatically attached to the plan.

        Provide at least one of `phases` or non-empty `action_plan_md` (optional supplemental notes
        in `action_plan_md` are appended after the rendered phases). Every PMID, DOI, or YouTube
        ID/URL in `cited_sources` or inline markdown is strictly verified against local `paper_cache`
        and `video_cache` (unverified or invented IDs are rejected). An empty `cited_sources` list
        is allowed for minor plan tweaks, but triggers an evidence warning if the plan has no
        attached verified evidence.

        Args:
            condition_id: The integer ID of the condition from `save_condition` or `get_patient_overview`.
            title: Concise plan title (e.g., "Supraspinatus Tendinopathy - Phase 1 & 2").
            understanding_md: Personalized Pillar 1 Markdown (why, irritability, cross-condition interactions, stop rules).
            action_plan_md: Optional Pillar 2 Markdown. Omit when passing structured `phases` (auto-rendered from Exercise Cards), or provide supplemental notes / legacy freeform Pillar 2 Markdown.
            phases: Prefer v2 for repetitions and timed holds. Example:
                [{"schema_version":2,"phase_id":"p1","name":"First phase","exercises":[{"id":"e1","exercise_slug":"sample","dose":{"mode":"reps","sets":2,"reps":8,"sessions_per_week":2}}]}].
                Use stable unique phase_id and exercise id across edits, including repeated uses of one card.
                For timed mode replace reps with hold_seconds. Optional dose fields are load with load_unit
                (kg or lb), rest_seconds, tempo, effort and symptom_limit (last three are strings).
                Omit generated prescription. Retain notes and overrides. Optional exercise lists are
                equipment, constraint_ids (precautions:<condition_id>) and claim_ids (verified plan citations).
                Confirm equipment and missing constraints with the patient first. Never guess.
                Legacy schema for free text:
                `[{"name": "Phase 1: ...", "goal": "Optional phase goal", "exercises": [{"exercise_slug": "canonical-card-slug", "prescription": "3x12, 3-0-3 tempo, 3x/week", "effort_pain_target": "RPE 7, pain <= 3/10", "why_this_exercise": "Optional override", "notes": "Optional personalized note", "regression_override": "Optional override", "progression_override": "Optional override"}]}]`.
                Legacy required keys: phase `name`, non-empty `exercises`, and per-exercise `exercise_slug` and `prescription`. Every `exercise_slug` must match an existing Exercise Card saved via `save_exercise_card`.
                Version 2 phases may include review_date (YYYY-MM-DD) and criteria. Each criterion needs id,
                kind (goal, entry, exit, hold, regression or stop), description, requires_clearance (boolean)
                and reference_ids containing verified citations, precautions:<condition_id> or checkin:<id>
                for the target condition. Never infer clearance or advance based on a date alone.
                For revisions, preserve each prescription id. Optionally add rationale and
                checkin_ids (integer IDs from this condition) to individual prescriptions.
            clarification_id: After needs_clarification, ask about all missing items and record confirmed equipment via save_condition. Resume with only condition_id and clarification_id. For changes, submit the full revised plan instead.
            retry_draft_id: Use the draft_id from a pending receipt only when retrying unchanged inputs.
            cited_sources: Optional list of verified PMIDs, DOIs, and/or YouTube IDs/URLs already fetched via tools (e.g., ["PMID:32456789", "YT:abc12345678"]). Papers and videos linked on referenced Exercise Cards are merged automatically.

        Returns:
            Compact JSON receipt for the saved versioned plan (`status: "saved"` with ID, version,
            title, markdown char counts, phase/exercise counts and slugs, verified paper and video
            links, and any evidence or `verification_warnings`), or `status: "rejected"` with
            `critical_violations` if the pre-commit clinical safety audit blocks saving.
            Follow next_action. For repair, change only flagged section_id paths in the full
            plan and resubmit without retry_draft_id. Otherwise stop and ask for clarification.
            An outage returns pending with draft_id. Replaying a completed retry returns
            already_activated with the original plan ID and its current state.
        """
        if clarification_id is not None:
            if (
                title is not None
                or understanding_md is not None
                or action_plan_md
                or phases is not None
                or cited_sources is not None
                or retry_draft_id is not None
            ):
                return tool_error("Resume with only condition_id and clarification_id.")
            inputs: PlanInputs | ResumePlan = ResumePlan(condition_id, clarification_id)
        else:
            if title is None or understanding_md is None:
                return tool_error("Provide title and understanding_md for a new plan.")
            proposal: PlanInputs = {
                "condition_id": condition_id,
                "title": title,
                "understanding_md": understanding_md,
                "action_plan_md": action_plan_md,
                "phases": phases,
                "cited_sources": cited_sources,
            }
            inputs = proposal
        result = submit_plan(
            db,
            inputs,
            request=request,
            settings=settings,
            stage_llm=stage_llm,
            parent_trace_hook=parent_trace_hook,
            retry_draft_id=retry_draft_id,
        )
        if isinstance(result, SubmissionNotice):
            return tool_json(result.status, **result.details)
        return _saved_receipt(result)

    @tool
    def preview_weekly_schedule(
        availability: list[dict[str, object]],
        bookings: list[dict[str, object]],
        training: list[dict[str, object]],
    ) -> str:
        """Review one proposed week across active plans. Never combine or activate prescriptions.

        Use confirmed time windows. Each row has day (mon through sun), start and end
        in minutes after midnight. Use separate rows for individual exercise occurrences.

        Args:
            availability: Windows with equipment lists. Example [{"day":"mon","start":480,"end":540,"equipment":["band"]}].
            bookings: Proposed exercise windows with plan_id, phase_id and prescription_id from get_condition_details. Confirm the current phase first.
            training: Existing training windows with movement (card slug if known), demands (body area labels), equipment list and optional v2 dose. Missing dose stays unknown.

        Returns:
            A read-only preview with plan versions, conflicts and separate workloads. Ask for review
            and resolve conflicts before proposing any changes through normal verification.
        """
        from rehab_agent.application.plans.schedule import preview_week

        try:
            return tool_json("preview", **preview_week(db, availability, bookings, training))
        except ValueError as exc:
            return tool_error(str(exc))

    @tool
    def log_checkin(
        condition_id: int,
        pain_during: int | None = None,
        pain_24h: int | None = None,
        completed_summary: str = "",
        aggravating_factors: str = "",
        notes: str = "",
    ) -> str:
        """Log a workout or symptom check-in so future rehab adjustments remember how the body responded.

        Args:
            condition_id: The integer ID of the condition being tracked.
            pain_during: Pain score during exercise on a 0-10 scale (optional).
            pain_24h: Pain/stiffness score 24 hours after exercise on a 0-10 scale (optional).
            completed_summary: Exercises, loads, or reps completed.
            aggravating_factors: Specific movements or daily activities that flared symptoms.
            notes: Additional observations (e.g., better range of motion, morning stiffness).

        Returns:
            JSON representation of the logged check-in.
        """
        try:
            checkin = db.add_checkin(
                condition_id=condition_id,
                pain_during=pain_during,
                pain_24h=pain_24h,
                completed_summary=completed_summary,
                aggravating_factors=aggravating_factors,
                notes=notes,
            )
            return tool_json("logged", checkin=checkin)
        except ValueError as exc:
            return tool_error(str(exc))

    return [
        get_patient_overview,
        get_condition_details,
        compare_plan_versions,
        save_condition,
        save_rehab_plan,
        preview_weekly_schedule,
        log_checkin,
    ]


def _saved_receipt(result: SavedPlan) -> str:
    plan, prior_plan, verification = result.plan, result.prior_plan, result.verification
    extra: dict[str, object] = {}
    has_verified_evidence = bool(
        plan.get("verified_sources")
        or any(v.get("is_trusted_channel") for v in plan.get("verified_videos", []))
    )
    prior_has_evidence = bool(
        prior_plan
        and (
            prior_plan.get("verified_sources")
            or any(v.get("is_trusted_channel") for v in prior_plan.get("verified_videos", []))
        )
    )
    if not has_verified_evidence:
        if plan.get("verified_videos"):
            extra["evidence_warning"] = (
                "Plan has only non-trusted-channel YouTube videos and no verified PubMed "
                "papers or trusted-channel guides. Search PubMed (and optionally trusted "
                "YouTube channels) and attach verified clinical evidence."
            )
        elif prior_has_evidence:
            extra["evidence_warning"] = (
                "Plan saved without cited_sources on this revision. "
                "Previous plan version had verified sources; pass them explicitly if still applicable."
            )
        else:
            extra["evidence_warning"] = (
                "Plan saved with no verified cited_sources. For a new clinical rehab plan, "
                "search PubMed (and optionally trusted YouTube channels) and attach verified IDs."
            )

    saved_phases = plan["phases"]
    exercise_slugs: list[str] = []
    exercise_count = 0
    seen_slugs: set[str] = set()
    for phase in saved_phases:
        for ex in phase["exercises"]:
            exercise_count += 1
            slug = ex["exercise_slug"]
            if slug not in seen_slugs:
                seen_slugs.add(slug)
                exercise_slugs.append(slug)

    compact_plan = {
        "id": plan["id"],
        "condition_id": plan["condition_id"],
        "version": plan["version"],
        "title": plan["title"],
        "understanding_chars": len(plan["understanding_md"]),
        "action_plan_chars": len(plan["action_plan_md"]),
        "phase_count": len(saved_phases),
        "exercise_count": exercise_count,
        "exercise_slugs": exercise_slugs,
        "cited_sources": plan["cited_sources"],
        "verified_sources": plan["verified_sources"],
        "verified_videos": plan["verified_videos"],
        "created_at": plan["created_at"],
    }
    if verification is not None and verification.status != "skipped":
        extra["verification_status"] = verification.status
        if verification.warnings:
            extra["verification_warnings"] = [w.to_dict() for w in verification.warnings]
        extra["draft_id"] = verification.draft_id

    return tool_json("saved", plan=compact_plan, **extra)
