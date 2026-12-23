"""Strands tools for managing reusable, patient-agnostic Exercise Cards in SQLite."""

from __future__ import annotations

from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.responses import tool_error, tool_json


def create_exercise_tools(db: RehabDatabase) -> list[DecoratedFunctionTool[..., str]]:
    """Build Strands @tool functions for the structured local Exercise Card library."""

    @tool
    def list_exercise_cards(body_area: str | None = None) -> str:
        """List saved patient-agnostic Exercise Cards as a compact Tier-1 index.

        Args:
            body_area: Optional anatomical filter (e.g., "shoulder", "knee", "lumbar spine").

        Returns:
            JSON list of saved exercise summaries (slug, name, aliases, body_area, equipment, video/paper counts).
        """
        cards = db.exercises.list_cards(body_area=body_area)
        if not cards:
            return tool_json(
                "empty",
                message="No exercise cards saved yet.",
                exercises=[],
            )
        return tool_json("ok", count=len(cards), exercises=cards)

    @tool
    def get_exercise_cards(slugs: list[str]) -> str:
        """Batch-retrieve full structured Exercise Cards (cues, progressions, timestamped video demos, papers).

        Use this after `search_local_knowledge(..., scope="exercises")` or `list_exercise_cards` to
        pull details for all exercises in a rehab plan in a single tool call.

        Args:
            slugs: List of exercise slugs or names (e.g., ["side-lying-external-rotation", "scapular-wall-slide"]).

        Returns:
            JSON object with full `exercises` records and any `missing` slugs.
        """
        if not slugs:
            return tool_error("Provide at least one exercise slug or name.")
        found, missing = db.exercises.get_cards(slugs)
        if not found:
            return tool_json(
                "not_found",
                exercises=[],
                missing=missing,
                error="None of the requested exercise cards were found.",
            )
        return tool_json("ok", count=len(found), exercises=found, missing=missing)

    @tool
    def save_exercise_card(
        name: str,
        body_area: str,
        why_it_helps: str,
        cues: list[str],
        slug: str | None = None,
        aliases: list[str] | None = None,
        target_tissues: str | None = None,
        movement_pattern: str | None = None,
        equipment: str | None = None,
        regressions: list[str] | None = None,
        progressions: list[str] | None = None,
        precautions: str | None = None,
        demo_videos: list[str] | None = None,
        cited_sources: list[str] | None = None,
    ) -> str:
        """Create or update a reusable, patient-agnostic Exercise Card in local SQLite.

        Always search local exercise cards first (`search_local_knowledge(..., scope="exercises")`)
        and update an existing card rather than creating near-duplicates. Never include
        patient-specific sets, reps, loads, or personal health details—those belong in `plans`.
        When updating an existing slug, optional fields omitted (`None`) preserve their stored values.

        Every video in `demo_videos` must exist in `video_cache` (supports timestamped YouTube URLs
        like `https://www.youtube.com/watch?v=<id>&t=345s` or `YT:<id>@345`, verified against video
        duration). Every paper in `cited_sources` must exist in `paper_cache`.

        Args:
            name: Canonical movement name (e.g., "Side-Lying External Rotation").
            body_area: Primary anatomical region (e.g., "shoulder", "knee", "ankle", "lumbar spine").
            why_it_helps: Concise biomechanical/clinical rationale linking the movement to tissue adaptation.
            cues: 2-4 crisp form/execution cues.
            slug: Optional stable kebab-case slug (derived from `name` if omitted).
            aliases: Optional alternative names or abbreviations for search deduplication (e.g., ["sidelying ER", "dumbbell external rotation"]).
            target_tissues: Primary muscles/tendons/joints loaded (e.g., "infraspinatus, teres minor, posterior rotator cuff").
            movement_pattern: Movement category (e.g., "shoulder external rotation", "isometric hold", "hip hinge").
            equipment: Typical equipment options (e.g., "light dumbbell, rolled towel").
            regressions: Easier variations for higher irritability.
            progressions: Harder variations as load tolerance improves.
            precautions: General contraindications or positioning cautions (patient-agnostic).
            demo_videos: Optional list of verified YouTube URLs (with optional `&t=123s`) or `YT:<id>[@seconds]` already cached via YouTube tools.
            cited_sources: Optional list of verified PMIDs or DOIs already cached via literature tools.

        Returns:
            JSON representation of the saved Exercise Card with canonical timestamped video URLs and verified papers.
        """
        try:
            saved = db.exercises.upsert_card(
                name=name,
                body_area=body_area,
                why_it_helps=why_it_helps,
                cues=cues,
                slug=slug,
                aliases=aliases,
                target_tissues=target_tissues,
                movement_pattern=movement_pattern,
                equipment=equipment,
                regressions=regressions,
                progressions=progressions,
                precautions=precautions,
                demo_videos=demo_videos,
                cited_sources=cited_sources,
            )
            return tool_json("saved", exercise=saved)
        except ValueError as exc:
            return tool_error(str(exc))

    @tool
    def link_exercise_alternative(
        source_slug: str,
        target_slug: str,
        relationship: str,
        rationale: str,
    ) -> str:
        """Link two saved cards in one direction. This never changes any plan.

        Args:
            source_slug: Exact originating exercise slug.
            target_slug: Exact related exercise slug.
            relationship: progression, regression, equivalent or equipment.
            rationale: General movement or equipment rationale only. Never include a patient's
                identity, condition, restrictions, prescription, or other personal information.
        """
        try:
            db.exercises.link(source_slug, target_slug, relationship, rationale)
        except ValueError as exc:
            return tool_error(str(exc))
        return tool_json(
            "saved", source_slug=source_slug, target_slug=target_slug, relationship=relationship
        )

    @tool
    def review_exercise_alternatives(
        condition_id: int,
        version: int,
        prescription_id: str,
        relationship: str,
        depth: int = 1,
    ) -> str:
        """Find candidates for review only. Never substitute or advance a prescription directly.

        Review candidate cards and symptoms first. Respect withheld results. Use the normal
        save_rehab_plan verification process for any agreed change.

        Args:
            condition_id: Condition with the active structured plan.
            version: Exact active plan version.
            prescription_id: Stable exercise prescription ID in that version.
            relationship: progression, regression, equivalent or equipment.
            depth: Number of directed steps of the same kind to inspect (1 to 3).
        """
        try:
            review = db.exercises.review_alternatives(
                condition_id, version, prescription_id, relationship, depth
            )
        except ValueError as exc:
            return tool_error(str(exc))
        return tool_json("ok", **review)

    return [
        list_exercise_cards,
        get_exercise_cards,
        save_exercise_card,
        link_exercise_alternative,
        review_exercise_alternatives,
    ]
