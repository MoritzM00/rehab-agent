"""Strands tools for reading and writing durable local rehab memory (SQLite)."""

from __future__ import annotations

import json
from typing import Any

from strands import tool

from rehab_agent.db import RehabDatabase


def create_memory_tools(db: RehabDatabase) -> list[Any]:
    """Build Strands @tool functions bound to the given local RehabDatabase."""

    @tool
    def get_patient_context(include_resolved: bool = False) -> str:
        """Retrieve the user's saved medical diagnoses, latest rehab plans, and recent symptom check-ins.

        Call this at the start of a conversation or whenever referencing prior issues,
        precautions, equipment, or past flare-ups.

        Args:
            include_resolved: If True, also include conditions marked as resolved.

        Returns:
            A formatted JSON summary of stored conditions, latest plans, and recent check-ins.
        """
        snapshot = db.get_patient_snapshot(include_resolved=include_resolved)
        if not snapshot:
            return json.dumps(
                {
                    "status": "empty",
                    "message": "No conditions or history saved yet in local memory.",
                    "conditions": [],
                },
                indent=2,
            )
        return json.dumps({"status": "ok", "records": snapshot}, indent=2)

    @tool
    def save_condition(
        diagnosis: str,
        body_area: str,
        side: str = "unspecified",
        onset_notes: str = "",
        doctor_precautions: str = "",
        equipment: str = "",
        status: str = "active",
        condition_id: int | None = None,
    ) -> str:
        """Save a new doctor-diagnosed condition or update an existing one in local SQLite memory.

        Do not include personally identifying information (name, DOB, clinician name).

        Args:
            diagnosis: The formal diagnosis from a medical doctor or physiotherapist (e.g., "supraspinatus tendinopathy").
            body_area: Primary anatomical region (e.g., "shoulder", "hip", "knee", "lumbar spine").
            side: Affected side: "left", "right", "bilateral", or "unspecified".
            onset_notes: Duration, triggers, or relevant clinical history (anonymized).
            doctor_precautions: Specific movements, loads, or contraindications advised by the clinician.
            equipment: Available training equipment (e.g., "resistance bands, dumbbells, gym access").
            status: Condition status: "active", "monitoring", or "resolved".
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
            return json.dumps({"status": "saved", "condition": saved}, indent=2)
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)}, indent=2)

    @tool
    def save_rehab_plan(
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str,
        cited_sources: list[str] | None = None,
    ) -> str:
        """Save a versioned 2-pillar rehab plan for a stored condition.

        Args:
            condition_id: The integer ID of the condition from save_condition or get_patient_context.
            title: Concise plan title (e.g., "Supraspinatus Tendinopathy - Phase 1 & 2").
            understanding_md: Markdown for Pillar 1 (Understanding: mechanism, load principles, timelines, stop rules).
            action_plan_md: Markdown for Pillar 2 (Action Plan: phased exercises, why each exercise helps, sets/reps/RPE, progression).
            cited_sources: List of verified PMIDs or DOIs actually retrieved via literature tools (e.g., ["PMID:32456789"]).

        Returns:
            JSON representation of the saved versioned plan.
        """
        try:
            plan = db.save_plan(
                condition_id=condition_id,
                title=title,
                understanding_md=understanding_md,
                action_plan_md=action_plan_md,
                cited_sources=cited_sources or [],
            )
            return json.dumps({"status": "saved", "plan": plan}, indent=2)
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)}, indent=2)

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
            return json.dumps({"status": "logged", "checkin": checkin}, indent=2)
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)}, indent=2)

    return [get_patient_context, save_condition, save_rehab_plan, log_checkin]
