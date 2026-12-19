"""Local SQLite persistence facade for durable rehab memory and cached literature."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from rehab_agent.storage import fts as fts_index
from rehab_agent.storage.migrations import migrate_schema
from rehab_agent.storage.models import (
    CheckinRecord,
    ConditionDetails,
    ConditionRecord,
    ExerciseCardRecord,
    ExerciseCardSummary,
    KBTopicRecord,
    KBTopicRow,
    KnowledgeSearchHit,
    PaperRecord,
    PatientOverviewItem,
    PatientSnapshotItem,
    PlanRecord,
    TrustedChannelRecord,
    VideoRecord,
)
from rehab_agent.storage.repos import (
    clinical as clinical_repo,
)
from rehab_agent.storage.repos import (
    exercise as exercise_repo,
)
from rehab_agent.storage.repos import (
    kb as kb_repo,
)
from rehab_agent.storage.repos import (
    paper as paper_repo,
)
from rehab_agent.storage.repos import (
    plan as plan_repo,
)
from rehab_agent.storage.repos import (
    search as search_repo,
)
from rehab_agent.storage.repos import (
    video as video_repo,
)
from rehab_agent.storage.repos.clinical import VALID_CONDITION_SIDES, VALID_CONDITION_STATUSES
from rehab_agent.storage.repos.plan import PreparedPlan
from rehab_agent.storage.repos.video import DEFAULT_TRUSTED_CHANNELS
from rehab_agent.utils.fs import (
    ensure_private_dir,
    ensure_private_sqlite_files,
    touch_private_file,
)

__all__ = [
    "DEFAULT_TRUSTED_CHANNELS",
    "VALID_CONDITION_SIDES",
    "VALID_CONDITION_STATUSES",
    "RehabDatabase",
]


class RehabDatabase:
    """Thin, transparent SQLite facade for local-first rehab data."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        ensure_private_dir(self.db_path.parent)
        self.init_db()

    def _default_kb_dir(self) -> Path:
        return self.db_path.parent / "kb"

    @contextmanager
    def _connect(self, *, immediate: bool = False) -> Generator[sqlite3.Connection]:
        conn = sqlite3.connect(
            self.db_path,
            timeout=10.0,
            isolation_level=None if immediate else "DEFERRED",
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 10000;")
            if immediate:
                conn.execute("BEGIN IMMEDIATE;")
            yield conn
            if immediate:
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            else:
                conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            elif not immediate:
                conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create tables and apply pending SQLite schema migrations atomically."""
        touch_private_file(self.db_path)
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 10000;")
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("BEGIN IMMEDIATE;")
            try:
                self._migrate(conn)
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
        finally:
            conn.close()
            ensure_private_sqlite_files(self.db_path)

    def get_schema_version(self) -> int:
        """Return the current SQLite PRAGMA user_version."""
        with self._connect() as conn:
            row = conn.execute("PRAGMA user_version;").fetchone()
            return int(row[0]) if row else 0

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Apply idempotent, versioned migrations tracked via PRAGMA user_version."""
        migrate_schema(conn, kb_dir=self._default_kb_dir())

    # ------------------------------------------------------------------
    # Conditions, Plans & Check-ins
    # ------------------------------------------------------------------

    def upsert_condition(
        self,
        *,
        diagnosis: str,
        body_area: str,
        side: str | None = None,
        onset_notes: str | None = None,
        doctor_precautions: str | None = None,
        equipment: str | None = None,
        status: str | None = None,
        condition_id: int | None = None,
    ) -> ConditionRecord:
        """Insert a new condition or update an existing one by ID."""
        with self._connect(immediate=True) as conn:
            return clinical_repo.upsert_condition_in_conn(
                conn,
                diagnosis=diagnosis,
                body_area=body_area,
                side=side,
                onset_notes=onset_notes,
                doctor_precautions=doctor_precautions,
                equipment=equipment,
                status=status,
                condition_id=condition_id,
            )

    def list_conditions(self, *, include_resolved: bool = False) -> list[ConditionRecord]:
        """List stored conditions, newest updates first."""
        with self._connect() as conn:
            return clinical_repo.list_conditions_in_conn(conn, include_resolved=include_resolved)

    def get_condition(self, condition_id: int) -> ConditionRecord | None:
        """Retrieve a condition by ID."""
        with self._connect() as conn:
            return clinical_repo.get_condition_in_conn(conn, condition_id)

    def preview_plan_for_save(
        self,
        *,
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str = "",
        phases: Sequence[Mapping[str, object]] | None = None,
        cited_sources: list[str] | None = None,
        require_verified_sources: bool = False,
    ) -> PreparedPlan:
        """Validate, render, and resolve citations for a draft plan without writing to SQLite."""
        with self._connect() as conn:
            return plan_repo.prepare_plan_for_save_in_conn(
                conn,
                condition_id=condition_id,
                title=title,
                understanding_md=understanding_md,
                action_plan_md=action_plan_md,
                phases=phases,
                cited_sources=cited_sources,
                require_verified_sources=require_verified_sources,
            )

    def save_plan(
        self,
        *,
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str = "",
        phases: Sequence[Mapping[str, object]] | None = None,
        cited_sources: list[str] | None = None,
        require_verified_sources: bool = False,
    ) -> PlanRecord:
        """Save a new versioned 2-pillar rehab plan for a condition."""
        with self._connect(immediate=True) as conn:
            return plan_repo.save_plan_in_conn(
                conn,
                condition_id=condition_id,
                title=title,
                understanding_md=understanding_md,
                action_plan_md=action_plan_md,
                phases=phases,
                cited_sources=cited_sources,
                require_verified_sources=require_verified_sources,
            )

    def get_latest_plan(self, condition_id: int) -> PlanRecord | None:
        """Return the latest versioned plan for a condition."""
        with self._connect() as conn:
            return plan_repo.get_latest_plan_in_conn(conn, condition_id)

    def get_plan_by_version(self, condition_id: int, version: int) -> PlanRecord | None:
        """Return a specific versioned plan for a condition."""
        with self._connect() as conn:
            return plan_repo.get_plan_by_version_in_conn(conn, condition_id, version)

    def list_plans(self, condition_id: int | None = None) -> list[PlanRecord]:
        """List saved plans for one condition or all conditions."""
        with self._connect() as conn:
            return plan_repo.list_plans_in_conn(conn, condition_id)

    def add_checkin(
        self,
        *,
        condition_id: int,
        pain_during: int | None = None,
        pain_24h: int | None = None,
        completed_summary: str = "",
        aggravating_factors: str = "",
        notes: str = "",
    ) -> CheckinRecord:
        """Log a workout or symptom check-in for an existing condition."""
        with self._connect(immediate=True) as conn:
            return clinical_repo.add_checkin_in_conn(
                conn,
                condition_id=condition_id,
                pain_during=pain_during,
                pain_24h=pain_24h,
                completed_summary=completed_summary,
                aggravating_factors=aggravating_factors,
                notes=notes,
            )

    def list_checkins(
        self, condition_id: int | None = None, *, limit: int = 10
    ) -> list[CheckinRecord]:
        """List recent check-ins, newest first."""
        with self._connect() as conn:
            return clinical_repo.list_checkins_in_conn(conn, condition_id, limit=limit)

    # ------------------------------------------------------------------
    # Paper Cache, Trusted Channels & Video Cache
    # ------------------------------------------------------------------

    def cache_paper(self, paper: PaperRecord) -> None:
        """Store or refresh a retrieved scientific paper in local SQLite cache."""
        with self._connect(immediate=True) as conn:
            paper_repo.cache_paper_in_conn(conn, paper)

    def get_cached_paper(
        self, *, pmid: str | None = None, doi: str | None = None, pmcid: str | None = None
    ) -> PaperRecord | None:
        """Look up a cached paper by PMID, DOI, or PMCID."""
        with self._connect() as conn:
            return paper_repo.get_cached_paper_in_conn(conn, pmid=pmid, doi=doi, pmcid=pmcid)

    def resolve_verified_papers(
        self, identifiers: list[str]
    ) -> tuple[list[PaperRecord], list[str]]:
        """Return (verified_papers, unverified_raw_identifiers) using local paper_cache."""
        with self._connect() as conn:
            return paper_repo.resolve_verified_papers_in_conn(conn, identifiers)

    def resolve_verified_sources(
        self, identifiers: list[str]
    ) -> tuple[list[PaperRecord], list[VideoRecord], list[str]]:
        """Return (verified_papers, verified_videos, unverified_raw_identifiers)."""
        with self._connect() as conn:
            return paper_repo.resolve_verified_sources_in_conn(conn, identifiers)

    def list_trusted_channels(self) -> list[TrustedChannelRecord]:
        """List configured trusted YouTube channels ordered alphabetically."""
        with self._connect() as conn:
            return video_repo.list_trusted_channels_in_conn(conn)

    def upsert_trusted_channel(
        self, *, name: str, handle: str = "", channel_id: str = "", focus: str = ""
    ) -> TrustedChannelRecord:
        """Add or update a configured trusted YouTube channel."""
        with self._connect(immediate=True) as conn:
            return video_repo.upsert_trusted_channel_in_conn(
                conn, name=name, handle=handle, channel_id=channel_id, focus=focus
            )

    def remove_trusted_channel(self, identifier: str) -> bool:
        """Remove a configured trusted YouTube channel by name, handle, or channel ID."""
        with self._connect(immediate=True) as conn:
            return video_repo.remove_trusted_channel_in_conn(conn, identifier)

    def is_trusted_channel(self, *, channel_id: str = "", channel_title: str = "") -> bool:
        """Return True if the given channel ID or title matches a configured trusted channel."""
        with self._connect() as conn:
            return video_repo.is_channel_trusted_in_conn(
                conn, channel_id=channel_id, channel_title=channel_title
            )

    def cache_video(
        self, video: VideoRecord, *, trusted_override: bool | None = None
    ) -> VideoRecord:
        """Store or refresh a retrieved YouTube video in local SQLite cache."""
        with self._connect(immediate=True) as conn:
            return video_repo.cache_video_in_conn(conn, video, trusted_override=trusted_override)

    def get_cached_video(self, video_id: str) -> VideoRecord | None:
        """Look up a cached YouTube video by its 11-character video ID."""
        with self._connect() as conn:
            return video_repo.get_cached_video_in_conn(conn, video_id)

    def list_cached_videos(self, *, limit: int = 50) -> list[VideoRecord]:
        """List cached YouTube videos, newest fetches first."""
        with self._connect() as conn:
            return video_repo.list_cached_videos_in_conn(conn, limit=limit)

    # ------------------------------------------------------------------
    # Topic KBs & Exercise Cards
    # ------------------------------------------------------------------

    def upsert_kb_topic(
        self,
        *,
        slug: str,
        topic: str,
        file_path: str,
        evidence_tier: str,
        review_after_days: int,
        last_verified_at: str,
        source_keys: list[str],
        video_ids: list[str] | None = None,
        body_text: str | None = None,
        kb_dir: Path | None = None,
    ) -> KBTopicRecord:
        """Insert or update a KB topic row and replace its linked verified sources and videos."""
        with self._connect(immediate=True) as conn:
            return kb_repo.upsert_kb_topic_in_conn(
                conn,
                slug=slug,
                topic=topic,
                file_path=file_path,
                evidence_tier=evidence_tier,
                review_after_days=review_after_days,
                last_verified_at=last_verified_at,
                source_keys=source_keys,
                video_ids=video_ids,
                body_text=body_text,
                kb_dir=kb_dir or self._default_kb_dir(),
            )

    def get_kb_topic(self, slug: str) -> KBTopicRecord | None:
        """Retrieve a Topic KB metadata row along with linked papers and videos."""
        with self._connect() as conn:
            return kb_repo.get_kb_topic_in_conn(conn, slug)

    def get_kb_topic_rows(self, slugs: list[str]) -> dict[str, KBTopicRow]:
        """Batch-fetch lightweight kb_topics metadata rows without paper/video joins."""
        with self._connect() as conn:
            return kb_repo.get_kb_topic_rows_in_conn(conn, slugs)

    def list_kb_topics(self) -> list[KBTopicRow]:
        """List all stored Topic KB metadata rows."""
        with self._connect() as conn:
            return kb_repo.list_kb_topics_in_conn(conn)

    def delete_kb_topic(self, slug: str) -> bool:
        """Delete a Topic KB row and remove it from the FTS5 index."""
        with self._connect(immediate=True) as conn:
            return kb_repo.delete_kb_topic_in_conn(conn, slug)

    def upsert_exercise_card(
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
    ) -> ExerciseCardRecord:
        """Create or update a patient-agnostic Exercise Card with strict source verification."""
        with self._connect(immediate=True) as conn:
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
            )

    def get_exercise_card(self, slug_or_name: str) -> ExerciseCardRecord | None:
        """Retrieve a full structured Exercise Card by slug, name, or alias."""
        with self._connect() as conn:
            return exercise_repo.resolve_exercise_card_in_conn(conn, slug_or_name)

    def get_exercise_cards(self, slugs: list[str]) -> tuple[list[ExerciseCardRecord], list[str]]:
        """Batch-fetch Exercise Cards by slug or name, returning (found, missing)."""
        with self._connect() as conn:
            return exercise_repo.get_exercise_cards_in_conn(conn, slugs)

    def list_exercise_cards(self, *, body_area: str | None = None) -> list[ExerciseCardSummary]:
        """List saved Exercise Cards as compact Tier-1 summaries."""
        with self._connect() as conn:
            return exercise_repo.list_exercise_cards_in_conn(conn, body_area=body_area)

    def delete_exercise_card(self, slug_or_name: str) -> bool:
        """Delete an Exercise Card and remove it from the FTS5 index."""
        with self._connect(immediate=True) as conn:
            return exercise_repo.delete_exercise_card_in_conn(conn, slug_or_name)

    # ------------------------------------------------------------------
    # Unified FTS5 Search & Progressive Disclosure Queries
    # ------------------------------------------------------------------

    def rebuild_search_index(self, *, kb_dir: Path | None = None) -> dict[str, int]:
        """Rebuild the derived SQLite FTS5 index from all stored KBs, exercises, videos, and papers."""
        with self._connect(immediate=True) as conn:
            return fts_index.rebuild_search_index_in_conn(
                conn, kb_dir=kb_dir or self._default_kb_dir()
            )

    def search_knowledge(
        self, query: str, *, scope: str = "all", limit: int = 8
    ) -> list[KnowledgeSearchHit]:
        """Run BM25 full-text search across local KBs, Exercise Cards, cached videos, and papers."""
        with self._connect() as conn:
            return search_repo.search_knowledge_in_conn(conn, query, scope=scope, limit=limit)

    def get_patient_overview(self, *, include_resolved: bool = False) -> list[PatientOverviewItem]:
        """Return a lean Tier-1 index of conditions without full plan markdown blobs."""
        with self._connect() as conn:
            return clinical_repo.get_patient_overview_in_conn(
                conn, include_resolved=include_resolved
            )

    def get_condition_details(
        self, condition_id: int, *, recent_checkins: int = 5
    ) -> ConditionDetails | None:
        """Return Tier-2 full details for a single condition (latest plan + recent check-ins)."""
        with self._connect() as conn:
            return clinical_repo.get_condition_details_in_conn(
                conn, condition_id, recent_checkins=recent_checkins
            )

    def get_patient_snapshot(
        self, *, include_resolved: bool = False, recent_checkins_per_condition: int = 5
    ) -> list[PatientSnapshotItem]:
        """Return conditions enriched with their latest plan and recent check-ins."""
        with self._connect() as conn:
            return clinical_repo.get_patient_snapshot_in_conn(
                conn,
                include_resolved=include_resolved,
                recent_checkins_per_condition=recent_checkins_per_condition,
            )
