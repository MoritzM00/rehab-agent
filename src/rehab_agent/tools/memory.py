"""Strands tools for reading and writing durable local rehab memory (SQLite)."""

from __future__ import annotations

from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.responses import tool_error, tool_json


def create_memory_tools(db: RehabDatabase) -> list[DecoratedFunctionTool[..., str]]:
    """Build Strands @tool functions bound to the given local RehabDatabase."""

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
    def save_condition(
        diagnosis: str,
        body_area: str,
        side: str | None = None,
        onset_notes: str | None = None,
        doctor_precautions: str | None = None,
        equipment: str | None = None,
        status: str | None = None,
        condition_id: int | None = None,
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
            equipment: Available training equipment (e.g., "resistance bands, dumbbells, gym access").
            status: Condition status: "active", "monitoring", or "resolved" (defaults to "active" on create; preserves existing on update when omitted).
            condition_id: Optional existing condition ID to update instead of creating a new record.

        Returns:
            JSON representation of the saved condition record including its ID.
        """
        try:
            saved = db.upsert_condition(
                diagnosis=diagnosis,
                body_area=body_area,
                side=side,
                onset_notes=onset_notes,
                doctor_precautions=doctor_precautions,
                equipment=equipment,
                status=status,
                condition_id=condition_id,
            )
            return tool_json("saved", condition=saved)
        except ValueError as exc:
            return tool_error(str(exc))

    @tool
    def save_rehab_plan(
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str,
        cited_sources: list[str] | None = None,
    ) -> str:
        """Save a versioned, personalized 2-pillar rehab plan for a stored condition.

        Every PMID, DOI, or YouTube ID/URL passed in `cited_sources` is strictly verified
        against local `paper_cache` and `video_cache` (unverified or invented IDs are rejected).
        An empty list is allowed for minor plan tweaks (e.g., adjusting sets/reps), but triggers
        an evidence warning if the plan has no attached sources.

        Args:
            condition_id: The integer ID of the condition from `save_condition` or `get_patient_overview`.
            title: Concise plan title (e.g., "Supraspinatus Tendinopathy - Phase 1 & 2").
            understanding_md: Personalized Pillar 1 Markdown (why, irritability, cross-condition interactions, stop rules).
            action_plan_md: Personalized Pillar 2 Markdown (phased exercises, why each exercise helps, sets/reps/RPE, exercise demo links, progression).
            cited_sources: Optional list of verified PMIDs, DOIs, and/or YouTube IDs/URLs already fetched via tools (e.g., ["PMID:32456789", "YT:abc12345678"]).

        Returns:
            Compact JSON receipt for the saved versioned plan (ID, version, title, markdown char
            counts, verified paper and video links, and any evidence warning).
        """
        prior_plan = db.get_latest_plan(condition_id)
        try:
            plan = db.save_plan(
                condition_id=condition_id,
                title=title,
                understanding_md=understanding_md,
                action_plan_md=action_plan_md,
                cited_sources=cited_sources or [],
                require_verified_sources=True,
            )
        except ValueError as exc:
            return tool_error(str(exc))

        extra: dict[str, str] = {}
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
        compact_plan = {
            "id": plan["id"],
            "condition_id": plan["condition_id"],
            "version": plan["version"],
            "title": plan["title"],
            "understanding_chars": len(plan["understanding_md"]),
            "action_plan_chars": len(plan["action_plan_md"]),
            "cited_sources": plan["cited_sources"],
            "verified_sources": plan["verified_sources"],
            "verified_videos": plan["verified_videos"],
            "created_at": plan["created_at"],
        }
        return tool_json("saved", plan=compact_plan, **extra)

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
        save_condition,
        save_rehab_plan,
        log_checkin,
    ]
