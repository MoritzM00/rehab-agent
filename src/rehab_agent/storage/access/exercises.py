"""Database operations for exercises."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rehab_agent.storage.models import (
    ExerciseCardRecord,
    ExerciseCardSummary,
)
from rehab_agent.storage.repos import alternatives
from rehab_agent.storage.repos import exercise as exercise_repo

if TYPE_CHECKING:
    from rehab_agent.storage.db import RehabDatabase


@dataclass(frozen=True)
class ExercisesAccess:
    db: RehabDatabase

    def upsert_card(
        self,
        *,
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
        expected_revision: int | None = None,
    ) -> ExerciseCardRecord:
        """Create or update a patient-agnostic Exercise Card with strict source verification."""
        with self.db._connect(immediate=True) as conn:
            return exercise_repo.upsert_exercise_card_in_conn(
                conn,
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
                expected_revision=expected_revision,
            )

    def get_card(self, slug_or_name: str) -> ExerciseCardRecord | None:
        """Retrieve a full structured Exercise Card by slug, name, or alias."""
        with self.db._connect() as conn:
            return exercise_repo.resolve_exercise_card_in_conn(conn, slug_or_name)

    def get_cards(self, slugs: list[str]) -> tuple[list[ExerciseCardRecord], list[str]]:
        """Batch-fetch Exercise Cards by slug or name, returning (found, missing)."""
        with self.db._connect() as conn:
            return exercise_repo.get_exercise_cards_in_conn(conn, slugs)

    def list_cards(self, *, body_area: str | None = None) -> list[ExerciseCardSummary]:
        """List saved Exercise Cards as compact Tier-1 summaries."""
        with self.db._connect() as conn:
            return exercise_repo.list_exercise_cards_in_conn(conn, body_area=body_area)

    def delete_card(self, slug_or_name: str) -> bool:
        """Delete an Exercise Card and remove it from the FTS5 index."""
        with self.db._connect(immediate=True) as conn:
            return exercise_repo.delete_exercise_card_in_conn(conn, slug_or_name)

    def link(self, source_slug: str, target_slug: str, relationship: str, rationale: str) -> None:
        with self.db._connect(immediate=True) as conn:
            alternatives.link_in_conn(conn, source_slug, target_slug, relationship, rationale)

    def review_alternatives(
        self,
        condition_id: int,
        version: int,
        prescription_id: str,
        relationship: str,
        depth: int = 1,
    ) -> alternatives.AlternativeReview:
        with self.db._connect() as conn:
            conn.execute("BEGIN")
            return alternatives.review_in_conn(
                conn, condition_id, version, prescription_id, relationship, depth
            )
