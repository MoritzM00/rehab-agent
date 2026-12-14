"""Local SQLite persistence for durable rehab memory and cached literature."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from rehab_agent.storage.models import (
    CheckinRecord,
    ConditionDetails,
    ConditionRecord,
    ExerciseCardRecord,
    ExerciseCardSummary,
    ExerciseVideoRecord,
    KBTopicRecord,
    KBTopicRow,
    KnowledgeSearchHit,
    LastCheckinSummary,
    LinkedPaperRecord,
    PaperRecord,
    PatientOverviewItem,
    PatientSnapshotItem,
    PlanOverviewSummary,
    PlanRecord,
    PlanVersionSummary,
    SearchEntityType,
    TrustedChannelRecord,
    VideoBase,
    VideoChapter,
    VideoRecord,
)
from rehab_agent.storage.schema import (
    SCHEMA_SQL,
    SCHEMA_V2_SQL,
    SCHEMA_V3_SQL,
    SCHEMA_V6_SQL,
    SCHEMA_VERSION,
)
from rehab_agent.utils.fs import ensure_private_file
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    extract_citations_from_text,
    format_canonical_citation,
    format_youtube_citation,
    parse_identifier,
    parse_pmcid,
    parse_source_identifier,
    parse_youtube_video_ref,
    slugify_slug,
)
from rehab_agent.utils.time import utc_now

VALID_CONDITION_SIDES: frozenset[str] = frozenset({"left", "right", "bilateral", "unspecified"})
VALID_CONDITION_STATUSES: frozenset[str] = frozenset({"active", "monitoring", "resolved"})

DEFAULT_TRUSTED_CHANNELS: tuple[tuple[str, str, str], ...] = (
    (
        "E3 Rehab",
        "@E3Rehab",
        "Evidence-based rehab, injury education, and exercise progressions",
    ),
    (
        "Jeff Nippard",
        "@JeffNippard",
        "Science-based strength training technique and programming",
    ),
    (
        "Squat University",
        "@SquatUniversity",
        "Mobility, movement screening, and barbell injury rehabilitation",
    ),
    (
        "The Kneesovertoesguy",
        "@TheKneesovertoesguy",
        "Joint resilience, end-range strength, and lower-body rehab progressions",
    ),
)


_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*\n?", re.DOTALL)
_VERIFIED_SOURCES_HEADING_RE = re.compile(r"(?im)^\s*#{1,3}\s+verified\s+sources\b.*$")

_SEARCH_SCOPE_MAP: dict[str, tuple[SearchEntityType, ...] | None] = {
    "all": None,
    "topic": ("topic",),
    "topics": ("topic",),
    "exercise": ("exercise",),
    "exercises": ("exercise",),
    "video": ("video",),
    "videos": ("video",),
    "paper": ("paper",),
    "papers": ("paper",),
}


def _clean_str_list(items: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        val = " ".join(str(raw).split()).strip()
        if val and val.lower() not in seen:
            seen.add(val.lower())
            cleaned.append(val)
    return cleaned


def _extract_kb_indexable_body(markdown_text: str) -> str:
    stripped = _FRONTMATTER_RE.sub("", markdown_text).strip()
    lines = stripped.splitlines()
    for idx, line in enumerate(lines):
        if _VERIFIED_SOURCES_HEADING_RE.match(line):
            return "\n".join(lines[:idx]).rstrip()
    return stripped


def _build_fts_queries(raw_query: str) -> tuple[list[str], str, str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _FTS_TOKEN_RE.findall(raw_query.lower()):
        if match not in seen:
            seen.add(match)
            tokens.append(match)
    if not tokens:
        return [], "", ""
    terms = [f'"{tok}"*' if len(tok) >= 2 else f'"{tok}"' for tok in tokens]
    and_query = " ".join(terms)
    or_query = " OR ".join(terms) if len(terms) > 1 else ""
    return tokens, and_query, or_query


def _normalize_handle(raw: str) -> str:
    clean = raw.strip()
    if not clean:
        return ""
    return clean if clean.startswith("@") else f"@{clean}"


def _parse_str_list(raw: str | None) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


def _parse_chapters(raw: str | None) -> list[VideoChapter]:
    try:
        parsed = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    chapters: list[VideoChapter] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        chapters.append(
            {
                "time": str(item.get("time", "")),
                "seconds": int(item.get("seconds", 0)),
                "title": str(item.get("title", "")),
                "url": str(item.get("url", "")),
            }
        )
    return chapters


class RehabDatabase:
    """Thin, transparent SQLite wrapper for local-first rehab data."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create tables and apply any pending SQLite schema migrations."""
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            self._migrate(conn)
        ensure_private_file(self.db_path)

    def get_schema_version(self) -> int:
        """Return the current SQLite PRAGMA user_version."""
        with self._connect() as conn:
            row = conn.execute("PRAGMA user_version;").fetchone()
            return int(row[0]) if row else 0

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Apply idempotent, versioned migrations tracked via PRAGMA user_version."""
        current_version = int(conn.execute("PRAGMA user_version;").fetchone()[0])
        if current_version < 1:
            conn.executescript(SCHEMA_SQL)
            conn.execute("PRAGMA user_version = 1;")
            current_version = 1
        if current_version < 2:
            conn.executescript(SCHEMA_V2_SQL)
            conn.execute("PRAGMA user_version = 2;")
            current_version = 2
        if current_version < 3:
            conn.executescript(SCHEMA_V3_SQL)
            now = utc_now()
            for name, handle, focus in DEFAULT_TRUSTED_CHANNELS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO trusted_channels (
                        name, handle, channel_id, focus, created_at, updated_at
                    ) VALUES (?, ?, '', ?, ?, ?)
                    """,
                    (name, handle, focus, now, now),
                )
            conn.execute("PRAGMA user_version = 3;")
            current_version = 3
        if current_version < 4:
            columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(kb_sources);").fetchall()
            }
            if "key_takeaway" in columns:
                conn.execute("ALTER TABLE kb_sources DROP COLUMN key_takeaway;")
            conn.execute("PRAGMA user_version = 4;")
            current_version = 4
        if current_version < 5:
            paper_columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(paper_cache);").fetchall()
            }
            if "pmcid" not in paper_columns:
                conn.execute("ALTER TABLE paper_cache ADD COLUMN pmcid TEXT NOT NULL DEFAULT '';")
            if "full_text" not in paper_columns:
                conn.execute(
                    "ALTER TABLE paper_cache ADD COLUMN full_text TEXT NOT NULL DEFAULT '';"
                )
            conn.execute("PRAGMA user_version = 5;")
            current_version = 5
        if current_version < 6:
            conn.executescript(SCHEMA_V6_SQL)
            self._rebuild_search_index_in_conn(conn)
            conn.execute("PRAGMA user_version = 6;")
            current_version = 6
        if current_version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {current_version} is newer than supported "
                f"version {SCHEMA_VERSION}."
            )

    @staticmethod
    def _require_condition(conn: sqlite3.Connection, condition_id: int) -> None:
        existing = conn.execute(
            "SELECT id FROM conditions WHERE id = ?",
            (condition_id,),
        ).fetchone()
        if existing is None:
            raise ValueError(f"Condition ID {condition_id} not found.")

    # ------------------------------------------------------------------
    # Conditions (doctor-diagnosed issues)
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
        """Insert a new condition or update an existing one by ID.

        When updating (`condition_id` is set), optional fields left as ``None`` preserve
        their existing persisted values so partial updates cannot silently wipe
        ``doctor_precautions`` or other clinical metadata.
        """
        clean_diagnosis = diagnosis.strip()
        if not clean_diagnosis:
            raise ValueError("diagnosis cannot be empty.")
        clean_body_area = body_area.strip()
        if not clean_body_area:
            raise ValueError("body_area cannot be empty.")

        now = utc_now()

        with self._connect() as conn:
            if condition_id is not None:
                existing_row = conn.execute(
                    "SELECT * FROM conditions WHERE id = ?",
                    (condition_id,),
                ).fetchone()
                if existing_row is None:
                    raise ValueError(f"Condition ID {condition_id} not found.")
                clean_side = (
                    (side.strip().lower() or "unspecified")
                    if side is not None
                    else str(existing_row["side"])
                )
                clean_status = (
                    (status.strip().lower() or "active")
                    if status is not None
                    else str(existing_row["status"])
                )
                if clean_side not in VALID_CONDITION_SIDES:
                    allowed = ", ".join(sorted(VALID_CONDITION_SIDES))
                    raise ValueError(f"Invalid side '{side}'. Allowed values: {allowed}.")
                if clean_status not in VALID_CONDITION_STATUSES:
                    allowed = ", ".join(sorted(VALID_CONDITION_STATUSES))
                    raise ValueError(f"Invalid status '{status}'. Allowed values: {allowed}.")

                clean_onset = (
                    onset_notes.strip()
                    if onset_notes is not None
                    else str(existing_row["onset_notes"])
                )
                clean_precautions = (
                    doctor_precautions.strip()
                    if doctor_precautions is not None
                    else str(existing_row["doctor_precautions"])
                )
                clean_equipment = (
                    equipment.strip() if equipment is not None else str(existing_row["equipment"])
                )

                conn.execute(
                    """
                    UPDATE conditions
                    SET diagnosis = ?,
                        body_area = ?,
                        side = ?,
                        onset_notes = ?,
                        doctor_precautions = ?,
                        equipment = ?,
                        status = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_diagnosis,
                        clean_body_area,
                        clean_side,
                        clean_onset,
                        clean_precautions,
                        clean_equipment,
                        clean_status,
                        now,
                        condition_id,
                    ),
                )
                row_id = condition_id
            else:
                clean_side = (side.strip().lower() if side is not None else "") or "unspecified"
                clean_status = (status.strip().lower() if status is not None else "") or "active"
                if clean_side not in VALID_CONDITION_SIDES:
                    allowed = ", ".join(sorted(VALID_CONDITION_SIDES))
                    raise ValueError(f"Invalid side '{side}'. Allowed values: {allowed}.")
                if clean_status not in VALID_CONDITION_STATUSES:
                    allowed = ", ".join(sorted(VALID_CONDITION_STATUSES))
                    raise ValueError(f"Invalid status '{status}'. Allowed values: {allowed}.")

                cursor = conn.execute(
                    """
                    INSERT INTO conditions (
                        diagnosis, body_area, side, onset_notes,
                        doctor_precautions, equipment, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_diagnosis,
                        clean_body_area,
                        clean_side,
                        (onset_notes or "").strip(),
                        (doctor_precautions or "").strip(),
                        (equipment or "").strip(),
                        clean_status,
                        now,
                        now,
                    ),
                )
                assert cursor.lastrowid is not None
                row_id = int(cursor.lastrowid)

            row = conn.execute("SELECT * FROM conditions WHERE id = ?", (row_id,)).fetchone()
            return cast(ConditionRecord, dict(row))

    @staticmethod
    def _list_conditions_in_conn(
        conn: sqlite3.Connection,
        *,
        include_resolved: bool = False,
    ) -> list[ConditionRecord]:
        if include_resolved:
            rows = conn.execute(
                "SELECT * FROM conditions ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM conditions
                WHERE status != 'resolved'
                ORDER BY updated_at DESC, id DESC
                """
            ).fetchall()
        return [cast(ConditionRecord, dict(r)) for r in rows]

    def list_conditions(self, *, include_resolved: bool = False) -> list[ConditionRecord]:
        """List stored conditions, newest updates first."""
        with self._connect() as conn:
            return self._list_conditions_in_conn(conn, include_resolved=include_resolved)

    def get_condition(self, condition_id: int) -> ConditionRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM conditions WHERE id = ?",
                (condition_id,),
            ).fetchone()
            return cast(ConditionRecord, dict(row)) if row else None

    # ------------------------------------------------------------------
    # Rehab Plans (versioned 2-pillar plans)
    # ------------------------------------------------------------------

    def save_plan(
        self,
        *,
        condition_id: int,
        title: str,
        understanding_md: str,
        action_plan_md: str,
        cited_sources: list[str] | None = None,
        require_verified_sources: bool = False,
    ) -> PlanRecord:
        """Save a new versioned 2-pillar rehab plan for a condition.

        When require_verified_sources is True, every provided identifier in cited_sources
        AND every inline citation in understanding_md / action_plan_md must match a paper
        or video already stored in local paper_cache / video_cache.
        """
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Plan title cannot be empty.")
        clean_understanding = understanding_md.strip()
        if not clean_understanding:
            raise ValueError("Plan understanding_md cannot be empty.")
        clean_action_plan = action_plan_md.strip()
        if not clean_action_plan:
            raise ValueError("Plan action_plan_md cannot be empty.")

        now = utc_now()
        raw_sources = [s.strip() for s in (cited_sources or []) if s and s.strip()]

        with self._connect() as conn:
            self._require_condition(conn, condition_id)

            verified_papers, verified_videos, unverified = self._resolve_verified_sources_in_conn(
                conn, raw_sources
            )
            if require_verified_sources and unverified:
                joined = ", ".join(unverified)
                raise ValueError(
                    f"Unverified cited_sources (not found in local paper_cache or video_cache): "
                    f"{joined}. Retrieve and verify each source with search_pubmed, "
                    "fetch_paper_details, search_youtube, or get_youtube_video first."
                )

            if require_verified_sources:
                inline_citations = extract_citations_from_text(
                    f"{clean_understanding}\n{clean_action_plan}",
                    include_youtube=True,
                    include_pmcid=True,
                )
                if inline_citations:
                    inline_papers, inline_videos, unverified_inline = (
                        self._resolve_verified_sources_in_conn(conn, inline_citations)
                    )
                    if unverified_inline:
                        joined_inline = ", ".join(unverified_inline)
                        raise ValueError(
                            "Unverified inline citations in plan markdown (not found in local "
                            f"paper_cache or video_cache): {joined_inline}. Retrieve and verify "
                            "each source with search_pubmed, fetch_paper_details, search_youtube, "
                            "or get_youtube_video first."
                        )
                    seen_paper_keys = {str(p.get("cache_key", "")) for p in verified_papers}
                    for paper in inline_papers:
                        key = str(paper.get("cache_key", ""))
                        if key and key not in seen_paper_keys:
                            seen_paper_keys.add(key)
                            verified_papers.append(paper)
                    seen_video_ids = {v["video_id"] for v in verified_videos}
                    for video in inline_videos:
                        if video["video_id"] not in seen_video_ids:
                            seen_video_ids.add(video["video_id"])
                            verified_videos.append(video)

            if (verified_papers or verified_videos) and not unverified:
                stored_sources = [
                    format_canonical_citation(p.get("pmid"), p.get("doi"))
                    or str(p.get("pmcid") or "")
                    for p in verified_papers
                ] + [format_youtube_citation(v["video_id"]) for v in verified_videos]
                stored_sources = [s for s in stored_sources if s]
            else:
                stored_sources = raw_sources

            max_ver_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_ver FROM plans WHERE condition_id = ?",
                (condition_id,),
            ).fetchone()
            next_version = int(max_ver_row["max_ver"]) + 1

            cursor = conn.execute(
                """
                INSERT INTO plans (
                    condition_id, version, title,
                    understanding_md, action_plan_md,
                    cited_sources_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    condition_id,
                    next_version,
                    clean_title,
                    clean_understanding,
                    clean_action_plan,
                    json.dumps(stored_sources),
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            plan_id = int(cursor.lastrowid)

            for paper in verified_papers:
                cache_key = paper.get("cache_key")
                if cache_key:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO plan_sources (plan_id, paper_cache_key)
                        VALUES (?, ?)
                        """,
                        (plan_id, cache_key),
                    )

            for video in verified_videos:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO plan_videos (plan_id, video_id)
                    VALUES (?, ?)
                    """,
                    (plan_id, video["video_id"]),
                )

            conn.execute(
                "UPDATE conditions SET updated_at = ? WHERE id = ?",
                (now, condition_id),
            )
            row = conn.execute(
                "SELECT * FROM plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
            return self._hydrate_plan(row, conn)

    def _get_latest_plan_in_conn(
        self,
        conn: sqlite3.Connection,
        condition_id: int,
    ) -> PlanRecord | None:
        row = conn.execute(
            """
            SELECT * FROM plans
            WHERE condition_id = ?
            ORDER BY version DESC, id DESC
            LIMIT 1
            """,
            (condition_id,),
        ).fetchone()
        return self._hydrate_plan(row, conn) if row else None

    def get_latest_plan(self, condition_id: int) -> PlanRecord | None:
        with self._connect() as conn:
            return self._get_latest_plan_in_conn(conn, condition_id)

    def list_plans(self, condition_id: int | None = None) -> list[PlanRecord]:
        with self._connect() as conn:
            if condition_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM plans
                    WHERE condition_id = ?
                    ORDER BY version DESC, id DESC
                    """,
                    (condition_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM plans ORDER BY created_at DESC, id DESC"
                ).fetchall()
            return [self._hydrate_plan(r, conn) for r in rows]

    @staticmethod
    def _hydrate_video_base(row: sqlite3.Row) -> VideoBase:
        return {
            "video_id": str(row["video_id"]),
            "title": str(row["title"]),
            "channel_id": str(row["channel_id"]),
            "channel_title": str(row["channel_title"]),
            "published_at": str(row["published_at"]),
            "duration_seconds": (
                int(row["duration_seconds"]) if row["duration_seconds"] is not None else None
            ),
            "url": str(row["url"]),
            "is_trusted_channel": bool(row["is_trusted_channel"]),
        }

    @classmethod
    def _hydrate_video(cls, row: sqlite3.Row) -> VideoRecord:
        base = cls._hydrate_video_base(row)
        return {
            **base,
            "description": str(row["description"]),
            "chapters": _parse_chapters(row["chapters_json"]),
            "transcript": str(row["transcript"]),
            "transcript_language": str(row["transcript_language"]),
            "extracted_citations": _parse_str_list(row["extracted_citations_json"]),
            "fetched_at": str(row["fetched_at"]),
        }

    @classmethod
    def _hydrate_plan(
        cls,
        row: sqlite3.Row,
        conn: sqlite3.Connection | None = None,
    ) -> PlanRecord:
        plan_id = int(row["id"])
        verified_sources: list[LinkedPaperRecord] = []
        verified_videos: list[VideoBase] = []
        if conn is not None:
            linked = conn.execute(
                """
                SELECT pc.cache_key, pc.pmid, pc.doi, pc.title, pc.authors,
                       pc.journal, pc.pub_year, pc.pub_types, pc.url
                FROM plan_sources ps
                JOIN paper_cache pc ON pc.cache_key = ps.paper_cache_key
                WHERE ps.plan_id = ?
                ORDER BY pc.pub_year DESC, pc.cache_key ASC
                """,
                (plan_id,),
            ).fetchall()
            verified_sources = [cast(LinkedPaperRecord, dict(r)) for r in linked]

            linked_videos = conn.execute(
                """
                SELECT vc.video_id, vc.title, vc.channel_id, vc.channel_title,
                       vc.published_at, vc.duration_seconds, vc.url, vc.is_trusted_channel
                FROM plan_videos pv
                JOIN video_cache vc ON vc.video_id = pv.video_id
                WHERE pv.plan_id = ?
                ORDER BY vc.is_trusted_channel DESC, vc.published_at DESC, vc.video_id ASC
                """,
                (plan_id,),
            ).fetchall()
            verified_videos = [cls._hydrate_video_base(r) for r in linked_videos]

        return {
            "id": plan_id,
            "condition_id": int(row["condition_id"]),
            "version": int(row["version"]),
            "title": str(row["title"]),
            "understanding_md": str(row["understanding_md"]),
            "action_plan_md": str(row["action_plan_md"]),
            "cited_sources": _parse_str_list(row["cited_sources_json"]),
            "verified_sources": verified_sources,
            "verified_videos": verified_videos,
            "created_at": str(row["created_at"]),
        }

    # ------------------------------------------------------------------
    # Check-ins (symptom & workout progression log)
    # ------------------------------------------------------------------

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
        for label, score in (("pain_during", pain_during), ("pain_24h", pain_24h)):
            if score is not None and not (0 <= score <= 10):
                raise ValueError(f"{label} must be between 0 and 10 (got {score}).")

        now = utc_now()
        with self._connect() as conn:
            self._require_condition(conn, condition_id)

            cursor = conn.execute(
                """
                INSERT INTO checkins (
                    condition_id, pain_during, pain_24h,
                    completed_summary, aggravating_factors, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    condition_id,
                    pain_during,
                    pain_24h,
                    completed_summary.strip(),
                    aggravating_factors.strip(),
                    notes.strip(),
                    now,
                ),
            )
            conn.execute(
                "UPDATE conditions SET updated_at = ? WHERE id = ?",
                (now, condition_id),
            )
            assert cursor.lastrowid is not None
            row = conn.execute(
                "SELECT * FROM checkins WHERE id = ?",
                (int(cursor.lastrowid),),
            ).fetchone()
            return cast(CheckinRecord, dict(row))

    @staticmethod
    def _list_checkins_in_conn(
        conn: sqlite3.Connection,
        condition_id: int | None = None,
        *,
        limit: int = 10,
    ) -> list[CheckinRecord]:
        if condition_id is not None:
            query = "SELECT * FROM checkins WHERE condition_id = ? ORDER BY created_at DESC, id DESC LIMIT ?"
            params: tuple[int, ...] = (condition_id, limit)
        else:
            query = "SELECT * FROM checkins ORDER BY created_at DESC, id DESC LIMIT ?"
            params = (limit,)
        return [cast(CheckinRecord, dict(r)) for r in conn.execute(query, params).fetchall()]

    def list_checkins(
        self,
        condition_id: int | None = None,
        *,
        limit: int = 10,
    ) -> list[CheckinRecord]:
        with self._connect() as conn:
            return self._list_checkins_in_conn(conn, condition_id, limit=limit)

    # ------------------------------------------------------------------
    # Paper Cache (PubMed / Crossref literature cache)
    # ------------------------------------------------------------------

    def cache_paper(self, paper: PaperRecord) -> None:
        """Store or refresh a retrieved scientific paper in local SQLite cache."""
        pmid = (paper.get("pmid") or "").strip() or None
        doi = (paper.get("doi") or "").strip().lower() or None
        cache_key = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else "")
        if not cache_key:
            return

        now = utc_now()
        pmcid = (paper.get("pmcid") or "").strip().upper()
        full_text = (paper.get("full_text") or "").strip()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_cache (
                    cache_key, pmid, doi, pmcid, title, authors, journal,
                    pub_year, pub_types, abstract, full_text, url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    pmid = COALESCE(excluded.pmid, paper_cache.pmid),
                    doi = COALESCE(excluded.doi, paper_cache.doi),
                    pmcid = CASE
                        WHEN excluded.pmcid != '' THEN excluded.pmcid
                        ELSE paper_cache.pmcid
                    END,
                    title = excluded.title,
                    authors = excluded.authors,
                    journal = excluded.journal,
                    pub_year = excluded.pub_year,
                    pub_types = excluded.pub_types,
                    abstract = CASE
                        WHEN excluded.abstract != '' THEN excluded.abstract
                        ELSE paper_cache.abstract
                    END,
                    full_text = CASE
                        WHEN excluded.full_text != '' THEN excluded.full_text
                        ELSE paper_cache.full_text
                    END,
                    url = excluded.url,
                    fetched_at = excluded.fetched_at
                """,
                (
                    cache_key,
                    pmid,
                    doi,
                    pmcid,
                    (paper.get("title") or "").strip(),
                    (paper.get("authors") or "").strip(),
                    (paper.get("journal") or "").strip(),
                    str(paper.get("pub_year") or "").strip(),
                    (paper.get("pub_types") or "").strip(),
                    (paper.get("abstract") or "").strip(),
                    full_text,
                    (paper.get("url") or "").strip(),
                    now,
                ),
            )
            cached = self._get_cached_paper_in_conn(conn, pmid=pmid, doi=doi)
            if cached is not None:
                self._index_paper_in_conn(conn, cached)

    def get_cached_paper(
        self,
        *,
        pmid: str | None = None,
        doi: str | None = None,
        pmcid: str | None = None,
    ) -> PaperRecord | None:
        with self._connect() as conn:
            return self._get_cached_paper_in_conn(conn, pmid=pmid, doi=doi, pmcid=pmcid)

    @staticmethod
    def _get_cached_paper_in_conn(
        conn: sqlite3.Connection,
        *,
        pmid: str | None = None,
        doi: str | None = None,
        pmcid: str | None = None,
    ) -> PaperRecord | None:
        if pmid:
            row = conn.execute(
                "SELECT * FROM paper_cache WHERE pmid = ? LIMIT 1",
                (pmid.strip(),),
            ).fetchone()
            if row:
                return cast(PaperRecord, dict(row))
        if doi:
            row = conn.execute(
                "SELECT * FROM paper_cache WHERE LOWER(doi) = LOWER(?) LIMIT 1",
                (doi.strip(),),
            ).fetchone()
            if row:
                return cast(PaperRecord, dict(row))
        if pmcid:
            row = conn.execute(
                "SELECT * FROM paper_cache WHERE UPPER(pmcid) = UPPER(?) LIMIT 1",
                (pmcid.strip(),),
            ).fetchone()
            if row:
                return cast(PaperRecord, dict(row))
        return None

    def _resolve_verified_papers_in_conn(
        self,
        conn: sqlite3.Connection,
        identifiers: list[str],
    ) -> tuple[list[PaperRecord], list[str]]:
        """Resolve raw PMID/DOI identifiers against paper_cache, preserving order."""
        verified: list[PaperRecord] = []
        seen_keys: set[str] = set()
        unverified: list[str] = []

        for raw in identifiers:
            clean = raw.strip()
            if not clean:
                continue
            parsed = parse_identifier(clean)
            if parsed is not None:
                id_type, clean_id = parsed
                paper = (
                    self._get_cached_paper_in_conn(conn, pmid=clean_id)
                    if id_type == "pmid"
                    else self._get_cached_paper_in_conn(conn, doi=clean_id)
                )
            else:
                pmcid = parse_pmcid(clean)
                if pmcid is None:
                    unverified.append(clean)
                    continue
                paper = self._get_cached_paper_in_conn(conn, pmcid=pmcid)
            if paper is None:
                unverified.append(clean)
                continue
            key = str(paper.get("cache_key", ""))
            if key not in seen_keys:
                seen_keys.add(key)
                verified.append(paper)

        return verified, unverified

    def resolve_verified_papers(
        self,
        identifiers: list[str],
    ) -> tuple[list[PaperRecord], list[str]]:
        """Return (verified_papers, unverified_raw_identifiers) using local paper_cache."""
        with self._connect() as conn:
            return self._resolve_verified_papers_in_conn(conn, identifiers)

    def _resolve_verified_sources_in_conn(
        self,
        conn: sqlite3.Connection,
        identifiers: list[str],
    ) -> tuple[list[PaperRecord], list[VideoRecord], list[str]]:
        """Resolve raw PMID/DOI/YouTube identifiers against local paper_cache and video_cache."""
        verified_papers: list[PaperRecord] = []
        verified_videos: list[VideoRecord] = []
        seen_paper_keys: set[str] = set()
        seen_video_ids: set[str] = set()
        unverified: list[str] = []

        for raw in identifiers:
            clean = raw.strip()
            if not clean:
                continue
            parsed = parse_source_identifier(clean)
            if parsed is None:
                unverified.append(clean)
                continue
            id_type, clean_id = parsed
            if id_type == "youtube":
                video = self._get_cached_video_in_conn(conn, clean_id)
                if video is None:
                    unverified.append(clean)
                    continue
                if clean_id not in seen_video_ids:
                    seen_video_ids.add(clean_id)
                    verified_videos.append(video)
                continue

            if id_type == "pmid":
                paper = self._get_cached_paper_in_conn(conn, pmid=clean_id)
            elif id_type == "doi":
                paper = self._get_cached_paper_in_conn(conn, doi=clean_id)
            else:
                paper = self._get_cached_paper_in_conn(conn, pmcid=clean_id)
            if paper is None:
                unverified.append(clean)
                continue
            key = str(paper.get("cache_key", ""))
            if key not in seen_paper_keys:
                seen_paper_keys.add(key)
                verified_papers.append(paper)

        return verified_papers, verified_videos, unverified

    def resolve_verified_sources(
        self,
        identifiers: list[str],
    ) -> tuple[list[PaperRecord], list[VideoRecord], list[str]]:
        """Return (verified_papers, verified_videos, unverified_raw_identifiers)."""
        with self._connect() as conn:
            return self._resolve_verified_sources_in_conn(conn, identifiers)

    # ------------------------------------------------------------------
    # Trusted YouTube Channels & Video Cache
    # ------------------------------------------------------------------

    @staticmethod
    def _is_channel_trusted_in_conn(
        conn: sqlite3.Connection,
        *,
        channel_id: str = "",
        channel_title: str = "",
    ) -> bool:
        cid = channel_id.strip()
        title = channel_title.strip()
        if cid:
            row = conn.execute(
                "SELECT 1 FROM trusted_channels WHERE channel_id = ? LIMIT 1",
                (cid,),
            ).fetchone()
            if row is not None:
                return True
            if title:
                # Only match by display name/handle for trusted rows whose channel_id
                # has not yet been resolved, preventing spoofing of resolved channels.
                row = conn.execute(
                    """
                    SELECT 1 FROM trusted_channels
                    WHERE channel_id = ''
                      AND (LOWER(name) = LOWER(?) OR LOWER(handle) = LOWER(?))
                    LIMIT 1
                    """,
                    (title, _normalize_handle(title)),
                ).fetchone()
                if row is not None:
                    return True
            return False
        if title:
            row = conn.execute(
                """
                SELECT 1 FROM trusted_channels
                WHERE LOWER(name) = LOWER(?) OR LOWER(handle) = LOWER(?)
                LIMIT 1
                """,
                (title, _normalize_handle(title)),
            ).fetchone()
            if row is not None:
                return True
        return False

    def _sync_video_trust_flags_in_conn(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            "SELECT video_id, channel_id, channel_title, is_trusted_channel FROM video_cache"
        ).fetchall()
        for row in rows:
            trusted = (
                1
                if self._is_channel_trusted_in_conn(
                    conn,
                    channel_id=str(row["channel_id"]),
                    channel_title=str(row["channel_title"]),
                )
                else 0
            )
            if int(row["is_trusted_channel"]) != trusted:
                conn.execute(
                    "UPDATE video_cache SET is_trusted_channel = ? WHERE video_id = ?",
                    (trusted, str(row["video_id"])),
                )

    def list_trusted_channels(self) -> list[TrustedChannelRecord]:
        """List configured trusted YouTube channels ordered alphabetically."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trusted_channels ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
            return [cast(TrustedChannelRecord, dict(r)) for r in rows]

    def upsert_trusted_channel(
        self,
        *,
        name: str,
        handle: str = "",
        channel_id: str = "",
        focus: str = "",
    ) -> TrustedChannelRecord:
        """Add or update a configured trusted YouTube channel."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Channel name cannot be empty.")

        clean_handle = _normalize_handle(handle)
        clean_cid = channel_id.strip()
        clean_focus = focus.strip()
        now = utc_now()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM trusted_channels WHERE LOWER(name) = LOWER(?)",
                (clean_name,),
            ).fetchone()
            if existing is None and clean_handle:
                existing = conn.execute(
                    "SELECT * FROM trusted_channels WHERE LOWER(handle) = LOWER(?)",
                    (clean_handle,),
                ).fetchone()
            if existing is None and clean_cid:
                existing = conn.execute(
                    "SELECT * FROM trusted_channels WHERE channel_id = ?",
                    (clean_cid,),
                ).fetchone()

            if existing is not None:
                row_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE trusted_channels
                    SET name = ?,
                        handle = CASE WHEN ? != '' THEN ? ELSE handle END,
                        channel_id = CASE WHEN ? != '' THEN ? ELSE channel_id END,
                        focus = CASE WHEN ? != '' THEN ? ELSE focus END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        clean_handle,
                        clean_handle,
                        clean_cid,
                        clean_cid,
                        clean_focus,
                        clean_focus,
                        now,
                        row_id,
                    ),
                )
            else:
                cursor = conn.execute(
                    """
                    INSERT INTO trusted_channels (
                        name, handle, channel_id, focus, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (clean_name, clean_handle, clean_cid, clean_focus, now, now),
                )
                assert cursor.lastrowid is not None
                row_id = int(cursor.lastrowid)

            self._sync_video_trust_flags_in_conn(conn)
            row = conn.execute(
                "SELECT * FROM trusted_channels WHERE id = ?",
                (row_id,),
            ).fetchone()
            return cast(TrustedChannelRecord, dict(row))

    def remove_trusted_channel(self, identifier: str) -> bool:
        """Remove a configured trusted YouTube channel by name, handle, or channel ID."""
        clean = identifier.strip()
        if not clean:
            return False
        norm_handle = _normalize_handle(clean)
        with self._connect() as conn:
            cursor = conn.execute(
                """
                DELETE FROM trusted_channels
                WHERE LOWER(name) = LOWER(?)
                   OR LOWER(handle) = LOWER(?)
                   OR channel_id = ?
                """,
                (clean, norm_handle, clean),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._sync_video_trust_flags_in_conn(conn)
            return deleted

    def is_trusted_channel(self, *, channel_id: str = "", channel_title: str = "") -> bool:
        """Return True if the given channel ID or title matches a configured trusted channel."""
        with self._connect() as conn:
            return self._is_channel_trusted_in_conn(
                conn, channel_id=channel_id, channel_title=channel_title
            )

    def cache_video(self, video: VideoRecord) -> VideoRecord:
        """Store or refresh a retrieved YouTube video in local SQLite cache."""
        video_id = video["video_id"].strip()
        if not video_id:
            raise ValueError("video_id cannot be empty.")

        now = utc_now()
        channel_id = (video.get("channel_id") or "").strip()
        channel_title = (video.get("channel_title") or "").strip()
        url = (video.get("url") or "").strip() or canonical_youtube_url(video_id)
        chapters = video.get("chapters") or []
        extracted = video.get("extracted_citations") or []

        with self._connect() as conn:
            existing_vid = conn.execute(
                "SELECT channel_id, channel_title FROM video_cache WHERE video_id = ?",
                (video_id,),
            ).fetchone()
            effective_channel_id = channel_id or (
                str(existing_vid["channel_id"]) if existing_vid is not None else ""
            )
            effective_channel_title = channel_title or (
                str(existing_vid["channel_title"]) if existing_vid is not None else ""
            )
            trusted = self._is_channel_trusted_in_conn(
                conn,
                channel_id=effective_channel_id,
                channel_title=effective_channel_title,
            )
            conn.execute(
                """
                INSERT INTO video_cache (
                    video_id, title, channel_id, channel_title, published_at,
                    duration_seconds, description, chapters_json, transcript,
                    transcript_language, extracted_citations_json, url,
                    is_trusted_channel, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE video_cache.title END,
                    channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE video_cache.channel_id END,
                    channel_title = CASE WHEN excluded.channel_title != '' THEN excluded.channel_title ELSE video_cache.channel_title END,
                    published_at = CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE video_cache.published_at END,
                    duration_seconds = COALESCE(excluded.duration_seconds, video_cache.duration_seconds),
                    description = CASE WHEN excluded.description != '' THEN excluded.description ELSE video_cache.description END,
                    chapters_json = CASE WHEN excluded.chapters_json != '[]' THEN excluded.chapters_json ELSE video_cache.chapters_json END,
                    transcript = CASE WHEN excluded.transcript != '' THEN excluded.transcript ELSE video_cache.transcript END,
                    transcript_language = CASE WHEN excluded.transcript_language != '' THEN excluded.transcript_language ELSE video_cache.transcript_language END,
                    extracted_citations_json = CASE WHEN excluded.extracted_citations_json != '[]' THEN excluded.extracted_citations_json ELSE video_cache.extracted_citations_json END,
                    url = excluded.url,
                    is_trusted_channel = excluded.is_trusted_channel,
                    fetched_at = excluded.fetched_at
                """,
                (
                    video_id,
                    (video.get("title") or "").strip(),
                    channel_id,
                    channel_title,
                    (video.get("published_at") or "").strip(),
                    video.get("duration_seconds"),
                    (video.get("description") or "").strip(),
                    json.dumps(chapters),
                    (video.get("transcript") or "").strip(),
                    (video.get("transcript_language") or "").strip(),
                    json.dumps(extracted),
                    url,
                    1 if trusted else 0,
                    now,
                ),
            )
            cached = self._get_cached_video_in_conn(conn, video_id)
            assert cached is not None
            self._index_video_in_conn(conn, cached)
            return cached

    @classmethod
    def _get_cached_video_in_conn(
        cls,
        conn: sqlite3.Connection,
        video_id: str,
    ) -> VideoRecord | None:
        row = conn.execute(
            "SELECT * FROM video_cache WHERE video_id = ? LIMIT 1",
            (video_id.strip(),),
        ).fetchone()
        return cls._hydrate_video(row) if row else None

    def get_cached_video(self, video_id: str) -> VideoRecord | None:
        """Look up a cached YouTube video by its 11-character video ID."""
        with self._connect() as conn:
            return self._get_cached_video_in_conn(conn, video_id)

    def list_cached_videos(self, *, limit: int = 50) -> list[VideoRecord]:
        """List cached YouTube videos, newest fetches first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM video_cache ORDER BY fetched_at DESC, video_id ASC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
            return [self._hydrate_video(r) for r in rows]

    # ------------------------------------------------------------------
    # Topic Knowledge Base Metadata & Verified Source Links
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
    ) -> KBTopicRecord:
        """Insert or update a KB topic row and replace its linked verified sources and videos."""
        now = utc_now()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT revision, created_at FROM kb_topics WHERE slug = ?",
                (slug,),
            ).fetchone()
            if existing is not None:
                next_revision = int(existing["revision"]) + 1
                conn.execute(
                    """
                    UPDATE kb_topics
                    SET topic = ?,
                        file_path = ?,
                        evidence_tier = ?,
                        review_after_days = ?,
                        revision = ?,
                        last_verified_at = ?,
                        updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        topic.strip(),
                        file_path,
                        evidence_tier,
                        int(review_after_days),
                        next_revision,
                        last_verified_at,
                        now,
                        slug,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO kb_topics (
                        slug, topic, file_path, evidence_tier,
                        review_after_days, revision, last_verified_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        slug,
                        topic.strip(),
                        file_path,
                        evidence_tier,
                        int(review_after_days),
                        last_verified_at,
                        now,
                        now,
                    ),
                )

            conn.execute("DELETE FROM kb_sources WHERE kb_slug = ?", (slug,))
            for cache_key in source_keys:
                conn.execute(
                    """
                    INSERT INTO kb_sources (kb_slug, paper_cache_key, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (slug, cache_key, now),
                )

            conn.execute("DELETE FROM kb_videos WHERE kb_slug = ?", (slug,))
            for video_id in video_ids or []:
                conn.execute(
                    """
                    INSERT INTO kb_videos (kb_slug, video_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (slug, video_id, now),
                )

            result = self._get_kb_topic_in_conn(conn, slug)
            assert result is not None
            self._index_kb_topic_in_conn(
                conn,
                slug=result["slug"],
                topic=result["topic"],
                file_path=result["file_path"],
                body_text=body_text,
            )
            return result

    @classmethod
    def _get_kb_topic_in_conn(cls, conn: sqlite3.Connection, slug: str) -> KBTopicRecord | None:
        row = conn.execute(
            "SELECT * FROM kb_topics WHERE slug = ?",
            (slug,),
        ).fetchone()
        if row is None:
            return None
        src_rows = conn.execute(
            """
            SELECT ks.paper_cache_key AS cache_key,
                   pc.pmid, pc.doi, pc.title, pc.authors, pc.journal,
                   pc.pub_year, pc.pub_types, pc.url
            FROM kb_sources ks
            JOIN paper_cache pc ON pc.cache_key = ks.paper_cache_key
            WHERE ks.kb_slug = ?
            ORDER BY pc.pub_year DESC, ks.paper_cache_key ASC
            """,
            (slug,),
        ).fetchall()
        sources = [cast(LinkedPaperRecord, dict(r)) for r in src_rows]

        vid_rows = conn.execute(
            """
            SELECT vc.video_id, vc.title, vc.channel_id, vc.channel_title,
                   vc.published_at, vc.duration_seconds, vc.url, vc.is_trusted_channel
            FROM kb_videos kv
            JOIN video_cache vc ON vc.video_id = kv.video_id
            WHERE kv.kb_slug = ?
            ORDER BY vc.is_trusted_channel DESC, vc.published_at DESC, vc.video_id ASC
            """,
            (slug,),
        ).fetchall()
        videos = [cls._hydrate_video_base(r) for r in vid_rows]

        return {
            "slug": str(row["slug"]),
            "topic": str(row["topic"]),
            "file_path": str(row["file_path"]),
            "evidence_tier": str(row["evidence_tier"]),
            "review_after_days": int(row["review_after_days"]),
            "revision": int(row["revision"]),
            "last_verified_at": str(row["last_verified_at"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "sources": sources,
            "videos": videos,
            "source_count": len(sources) + len(videos),
        }

    def get_kb_topic(self, slug: str) -> KBTopicRecord | None:
        with self._connect() as conn:
            return self._get_kb_topic_in_conn(conn, slug)

    def list_kb_topics(self) -> list[KBTopicRow]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT kt.*,
                       (SELECT COUNT(*) FROM kb_sources WHERE kb_slug = kt.slug)
                       + (SELECT COUNT(*) FROM kb_videos WHERE kb_slug = kt.slug) AS source_count
                FROM kb_topics kt
                ORDER BY kt.updated_at DESC, kt.slug ASC
                """
            ).fetchall()
            return [cast(KBTopicRow, dict(r)) for r in rows]

    def delete_kb_topic(self, slug: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM kb_topics WHERE slug = ?", (slug,))
            if cursor.rowcount > 0:
                self._delete_fts_in_conn(conn, entity_type="topic", entity_id=slug)
                return True
            return False

    # ------------------------------------------------------------------
    # Exercise Cards (Reusable Patient-Agnostic Exercise Library)
    # ------------------------------------------------------------------

    @staticmethod
    def _hydrate_exercise_summary(row: sqlite3.Row) -> ExerciseCardSummary:
        return {
            "slug": str(row["slug"]),
            "name": str(row["name"]),
            "aliases": _parse_str_list(row["aliases_json"]),
            "body_area": str(row["body_area"]),
            "target_tissues": str(row["target_tissues"]),
            "movement_pattern": str(row["movement_pattern"]),
            "equipment": str(row["equipment"]),
            "revision": int(row["revision"]),
            "demo_video_count": int(row["demo_video_count"]),
            "paper_count": int(row["paper_count"]),
            "updated_at": str(row["updated_at"]),
        }

    def _get_exercise_card_in_conn(
        self,
        conn: sqlite3.Connection,
        slug: str,
    ) -> ExerciseCardRecord | None:
        row = conn.execute(
            "SELECT * FROM exercise_cards WHERE slug = ?",
            (slug,),
        ).fetchone()
        if row is None:
            return None

        vid_rows = conn.execute(
            """
            SELECT ev.video_id, ev.start_seconds, ev.chapter_title,
                   vc.title, vc.channel_title, vc.is_trusted_channel
            FROM exercise_videos ev
            JOIN video_cache vc ON vc.video_id = ev.video_id
            WHERE ev.exercise_slug = ?
            ORDER BY vc.is_trusted_channel DESC, ev.created_at ASC, ev.video_id ASC
            """,
            (slug,),
        ).fetchall()
        demo_videos: list[ExerciseVideoRecord] = [
            {
                "video_id": str(r["video_id"]),
                "citation": format_youtube_citation(str(r["video_id"])),
                "title": str(r["title"]),
                "channel_title": str(r["channel_title"]),
                "is_trusted_channel": bool(r["is_trusted_channel"]),
                "start_seconds": int(r["start_seconds"]),
                "chapter_title": str(r["chapter_title"]),
                "url": canonical_youtube_url(
                    str(r["video_id"]),
                    start_seconds=int(r["start_seconds"]) or None,
                ),
            }
            for r in vid_rows
        ]

        paper_rows = conn.execute(
            """
            SELECT ep.paper_cache_key AS cache_key,
                   pc.pmid, pc.doi, pc.title, pc.authors, pc.journal,
                   pc.pub_year, pc.pub_types, pc.url
            FROM exercise_papers ep
            JOIN paper_cache pc ON pc.cache_key = ep.paper_cache_key
            WHERE ep.exercise_slug = ?
            ORDER BY pc.pub_year DESC, ep.paper_cache_key ASC
            """,
            (slug,),
        ).fetchall()
        verified_sources = [cast(LinkedPaperRecord, dict(r)) for r in paper_rows]

        return {
            "slug": str(row["slug"]),
            "name": str(row["name"]),
            "aliases": _parse_str_list(row["aliases_json"]),
            "body_area": str(row["body_area"]),
            "target_tissues": str(row["target_tissues"]),
            "movement_pattern": str(row["movement_pattern"]),
            "equipment": str(row["equipment"]),
            "why_it_helps": str(row["why_it_helps"]),
            "cues": _parse_str_list(row["cues_json"]),
            "regressions": _parse_str_list(row["regressions_json"]),
            "progressions": _parse_str_list(row["progressions_json"]),
            "precautions": str(row["precautions"]),
            "revision": int(row["revision"]),
            "demo_video_count": len(demo_videos),
            "paper_count": len(verified_sources),
            "demo_videos": demo_videos,
            "verified_sources": verified_sources,
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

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
        """Create or update a patient-agnostic Exercise Card with strict source verification.

        When updating an existing slug, optional fields left as ``None`` preserve their
        stored values (including linked ``demo_videos`` and ``cited_sources``).
        """
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Exercise name cannot be empty.")
        clean_body_area = body_area.strip().lower()
        if not clean_body_area:
            raise ValueError("body_area cannot be empty.")
        clean_why = why_it_helps.strip()
        if not clean_why:
            raise ValueError("why_it_helps cannot be empty.")
        clean_cues = _clean_str_list(cues)
        if not clean_cues:
            raise ValueError("At least one execution cue is required.")

        clean_slug = slugify_slug(
            slug if slug and slug.strip() else clean_name, label="exercise slug"
        )
        now = utc_now()

        with self._connect() as conn:
            # Resolve and strictly verify timestamped demo videos against video_cache.
            resolved_videos: list[tuple[str, int, str]] = []
            if demo_videos is not None:
                seen_vid_keys: set[tuple[str, int]] = set()
                unverified_videos: list[str] = []
                for raw_ref in demo_videos:
                    ref = raw_ref.strip()
                    if not ref:
                        continue
                    parsed = parse_youtube_video_ref(ref, allow_bare_id=False)
                    if parsed is None:
                        unverified_videos.append(ref)
                        continue
                    vid, start_sec = parsed
                    cached_vid = self._get_cached_video_in_conn(conn, vid)
                    if cached_vid is None:
                        unverified_videos.append(ref)
                        continue
                    duration = cached_vid.get("duration_seconds")
                    if duration is not None and start_sec > duration:
                        raise ValueError(
                            f"Timestamp {start_sec}s for YT:{vid} exceeds video duration "
                            f"({duration}s). Use a valid timestamp returned by get_youtube_video."
                        )
                    chapter_title = ""
                    if start_sec > 0:
                        matched_ch = next(
                            (ch for ch in cached_vid["chapters"] if ch["seconds"] == start_sec),
                            None,
                        )
                        if matched_ch is not None:
                            chapter_title = matched_ch["title"]
                    key = (vid, start_sec)
                    if key not in seen_vid_keys:
                        seen_vid_keys.add(key)
                        resolved_videos.append((vid, start_sec, chapter_title))

                if unverified_videos:
                    joined = ", ".join(unverified_videos)
                    raise ValueError(
                        f"Unverified demo_videos (not found in local video_cache): {joined}. "
                        "Retrieve each video with search_youtube or get_youtube_video first."
                    )

            # Resolve and strictly verify cited papers against paper_cache.
            verified_papers: list[PaperRecord] = []
            if cited_sources is not None:
                raw_papers = [s.strip() for s in cited_sources if s and s.strip()]
                verified_papers, unverified_papers = self._resolve_verified_papers_in_conn(
                    conn, raw_papers
                )
                if unverified_papers:
                    joined = ", ".join(unverified_papers)
                    raise ValueError(
                        f"Unverified cited_sources (not found in local paper_cache): {joined}. "
                        "Retrieve each paper with search_pubmed or fetch_paper_details first."
                    )

            existing = conn.execute(
                "SELECT * FROM exercise_cards WHERE slug = ?",
                (clean_slug,),
            ).fetchone()
            if existing is not None:
                next_rev = int(existing["revision"]) + 1
                aliases_json = (
                    json.dumps(_clean_str_list(aliases))
                    if aliases is not None
                    else str(existing["aliases_json"])
                )
                regressions_json = (
                    json.dumps(_clean_str_list(regressions))
                    if regressions is not None
                    else str(existing["regressions_json"])
                )
                progressions_json = (
                    json.dumps(_clean_str_list(progressions))
                    if progressions is not None
                    else str(existing["progressions_json"])
                )
                clean_target_tissues = (
                    target_tissues.strip()
                    if target_tissues is not None
                    else str(existing["target_tissues"])
                )
                clean_movement_pattern = (
                    movement_pattern.strip()
                    if movement_pattern is not None
                    else str(existing["movement_pattern"])
                )
                clean_equipment = (
                    equipment.strip() if equipment is not None else str(existing["equipment"])
                )
                clean_precautions = (
                    precautions.strip() if precautions is not None else str(existing["precautions"])
                )
                conn.execute(
                    """
                    UPDATE exercise_cards
                    SET name = ?,
                        aliases_json = ?,
                        body_area = ?,
                        target_tissues = ?,
                        movement_pattern = ?,
                        equipment = ?,
                        why_it_helps = ?,
                        cues_json = ?,
                        regressions_json = ?,
                        progressions_json = ?,
                        precautions = ?,
                        revision = ?,
                        updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        clean_name,
                        aliases_json,
                        clean_body_area,
                        clean_target_tissues,
                        clean_movement_pattern,
                        clean_equipment,
                        clean_why,
                        json.dumps(clean_cues),
                        regressions_json,
                        progressions_json,
                        clean_precautions,
                        next_rev,
                        now,
                        clean_slug,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO exercise_cards (
                        slug, name, aliases_json, body_area, target_tissues,
                        movement_pattern, equipment, why_it_helps, cues_json,
                        regressions_json, progressions_json, precautions,
                        revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        clean_slug,
                        clean_name,
                        json.dumps(_clean_str_list(aliases)),
                        clean_body_area,
                        (target_tissues or "").strip(),
                        (movement_pattern or "").strip(),
                        (equipment or "").strip(),
                        clean_why,
                        json.dumps(clean_cues),
                        json.dumps(_clean_str_list(regressions)),
                        json.dumps(_clean_str_list(progressions)),
                        (precautions or "").strip(),
                        now,
                        now,
                    ),
                )

            if demo_videos is not None:
                conn.execute("DELETE FROM exercise_videos WHERE exercise_slug = ?", (clean_slug,))
                for vid, start_sec, chapter_title in resolved_videos:
                    conn.execute(
                        """
                        INSERT INTO exercise_videos (
                            exercise_slug, video_id, start_seconds, chapter_title, created_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (clean_slug, vid, start_sec, chapter_title, now),
                    )

            if cited_sources is not None:
                conn.execute("DELETE FROM exercise_papers WHERE exercise_slug = ?", (clean_slug,))
                for paper in verified_papers:
                    cache_key = paper.get("cache_key")
                    if cache_key:
                        conn.execute(
                            """
                            INSERT INTO exercise_papers (exercise_slug, paper_cache_key)
                            VALUES (?, ?)
                            """,
                            (clean_slug, cache_key),
                        )

            card = self._get_exercise_card_in_conn(conn, clean_slug)
            assert card is not None
            self._index_exercise_in_conn(conn, card)
            return card

    def get_exercise_card(self, slug_or_name: str) -> ExerciseCardRecord | None:
        """Retrieve a full structured Exercise Card by slug or name."""
        try:
            clean_slug = slugify_slug(slug_or_name, label="exercise slug")
        except ValueError:
            return None
        with self._connect() as conn:
            return self._get_exercise_card_in_conn(conn, clean_slug)

    def get_exercise_cards(
        self,
        slugs: list[str],
    ) -> tuple[list[ExerciseCardRecord], list[str]]:
        """Batch-fetch Exercise Cards by slug or name, returning (found, missing)."""
        found: list[ExerciseCardRecord] = []
        missing: list[str] = []
        seen: set[str] = set()
        with self._connect() as conn:
            for raw in slugs:
                item = raw.strip()
                if not item:
                    continue
                try:
                    clean_slug = slugify_slug(item, label="exercise slug")
                except ValueError:
                    missing.append(item)
                    continue
                if clean_slug in seen:
                    continue
                card = self._get_exercise_card_in_conn(conn, clean_slug)
                if card is None:
                    missing.append(item)
                else:
                    seen.add(clean_slug)
                    found.append(card)
        return found, missing

    def list_exercise_cards(
        self,
        *,
        body_area: str | None = None,
    ) -> list[ExerciseCardSummary]:
        """List saved Exercise Cards as compact Tier-1 summaries."""
        area_filter = (body_area or "").strip().lower()
        with self._connect() as conn:
            if area_filter:
                rows = conn.execute(
                    """
                    SELECT ec.*,
                           (SELECT COUNT(*) FROM exercise_videos WHERE exercise_slug = ec.slug) AS demo_video_count,
                           (SELECT COUNT(*) FROM exercise_papers WHERE exercise_slug = ec.slug) AS paper_count
                    FROM exercise_cards ec
                    WHERE LOWER(ec.body_area) LIKE ?
                    ORDER BY ec.body_area ASC, ec.name COLLATE NOCASE ASC
                    """,
                    (f"%{area_filter}%",),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT ec.*,
                           (SELECT COUNT(*) FROM exercise_videos WHERE exercise_slug = ec.slug) AS demo_video_count,
                           (SELECT COUNT(*) FROM exercise_papers WHERE exercise_slug = ec.slug) AS paper_count
                    FROM exercise_cards ec
                    ORDER BY ec.body_area ASC, ec.name COLLATE NOCASE ASC
                    """
                ).fetchall()
            return [self._hydrate_exercise_summary(r) for r in rows]

    def delete_exercise_card(self, slug_or_name: str) -> bool:
        """Delete an Exercise Card and remove it from the FTS5 index."""
        try:
            clean_slug = slugify_slug(slug_or_name, label="exercise slug")
        except ValueError:
            return False
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM exercise_cards WHERE slug = ?", (clean_slug,))
            if cursor.rowcount > 0:
                self._delete_fts_in_conn(conn, entity_type="exercise", entity_id=clean_slug)
                return True
            return False

    # ------------------------------------------------------------------
    # Unified SQLite FTS5 Local Knowledge Index & Search
    # ------------------------------------------------------------------

    @staticmethod
    def _upsert_fts_in_conn(
        conn: sqlite3.Connection,
        *,
        entity_type: SearchEntityType,
        entity_id: str,
        title: str,
        aliases: str,
        body: str,
    ) -> None:
        conn.execute(
            "DELETE FROM knowledge_fts WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id),
        )
        conn.execute(
            """
            INSERT INTO knowledge_fts (entity_type, entity_id, title, aliases, body)
            VALUES (?, ?, ?, ?, ?)
            """,
            (entity_type, entity_id, title.strip(), aliases.strip(), body.strip()),
        )

    @staticmethod
    def _delete_fts_in_conn(
        conn: sqlite3.Connection,
        *,
        entity_type: SearchEntityType,
        entity_id: str,
    ) -> None:
        conn.execute(
            "DELETE FROM knowledge_fts WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id),
        )

    def _index_paper_in_conn(self, conn: sqlite3.Connection, paper: PaperRecord) -> None:
        cache_key = str(paper.get("cache_key") or "")
        if not cache_key:
            pmid = (paper.get("pmid") or "").strip()
            doi = (paper.get("doi") or "").strip().lower()
            cache_key = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else "")
        if not cache_key:
            return
        aliases = " ".join(
            part
            for part in (
                paper.get("pub_types") or "",
                paper.get("journal") or "",
                paper.get("pub_year") or "",
                paper.get("pmid") or "",
                paper.get("doi") or "",
                paper.get("pmcid") or "",
            )
            if part
        )
        self._upsert_fts_in_conn(
            conn,
            entity_type="paper",
            entity_id=cache_key,
            title=paper.get("title") or "",
            aliases=aliases,
            body=paper.get("abstract") or "",
        )

    def _index_video_in_conn(self, conn: sqlite3.Connection, video: VideoRecord) -> None:
        chapter_titles = " ".join(ch["title"] for ch in video["chapters"] if ch["title"])
        aliases = " ".join(
            part for part in (video["channel_title"], chapter_titles, video["video_id"]) if part
        )
        self._upsert_fts_in_conn(
            conn,
            entity_type="video",
            entity_id=video["video_id"],
            title=video["title"],
            aliases=aliases,
            body=video["description"],
        )

    def _index_exercise_in_conn(
        self,
        conn: sqlite3.Connection,
        card: ExerciseCardRecord,
    ) -> None:
        aliases = " ".join(
            part
            for part in (
                card["slug"].replace("-", " "),
                *card["aliases"],
                card["body_area"],
                card["target_tissues"],
                card["movement_pattern"],
                card["equipment"],
            )
            if part
        )
        body = " ".join(
            part
            for part in (
                card["why_it_helps"],
                *card["cues"],
                *card["regressions"],
                *card["progressions"],
                card["precautions"],
            )
            if part
        )
        self._upsert_fts_in_conn(
            conn,
            entity_type="exercise",
            entity_id=card["slug"],
            title=card["name"],
            aliases=aliases,
            body=body,
        )

    def _index_kb_topic_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        slug: str,
        topic: str,
        file_path: str,
        body_text: str | None = None,
    ) -> None:
        resolved_body = body_text
        if resolved_body is None:
            path = Path(file_path)
            if path.is_file():
                try:
                    resolved_body = _extract_kb_indexable_body(path.read_text(encoding="utf-8"))
                except OSError:
                    resolved_body = ""
            else:
                resolved_body = ""
        self._upsert_fts_in_conn(
            conn,
            entity_type="topic",
            entity_id=slug,
            title=topic,
            aliases=slug.replace("-", " "),
            body=resolved_body,
        )

    def _rebuild_search_index_in_conn(self, conn: sqlite3.Connection) -> dict[str, int]:
        conn.execute("DELETE FROM knowledge_fts;")
        counts = {"topics": 0, "exercises": 0, "videos": 0, "papers": 0}

        for row in conn.execute("SELECT slug, topic, file_path FROM kb_topics").fetchall():
            self._index_kb_topic_in_conn(
                conn,
                slug=str(row["slug"]),
                topic=str(row["topic"]),
                file_path=str(row["file_path"]),
            )
            counts["topics"] += 1

        for row in conn.execute("SELECT slug FROM exercise_cards").fetchall():
            card = self._get_exercise_card_in_conn(conn, str(row["slug"]))
            if card is not None:
                self._index_exercise_in_conn(conn, card)
                counts["exercises"] += 1

        for row in conn.execute("SELECT * FROM video_cache").fetchall():
            self._index_video_in_conn(conn, self._hydrate_video(row))
            counts["videos"] += 1

        for row in conn.execute("SELECT * FROM paper_cache").fetchall():
            self._index_paper_in_conn(conn, cast(PaperRecord, dict(row)))
            counts["papers"] += 1

        return counts

    def rebuild_search_index(self) -> dict[str, int]:
        """Rebuild the derived SQLite FTS5 index from all stored KBs, exercises, videos, and papers."""
        with self._connect() as conn:
            return self._rebuild_search_index_in_conn(conn)

    def _enrich_search_hit_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        entity_type: SearchEntityType,
        entity_id: str,
        tokens: list[str],
    ) -> dict[str, object]:
        if entity_type == "topic":
            row = conn.execute(
                """
                SELECT kt.slug, kt.evidence_tier, kt.last_verified_at, kt.review_after_days,
                       (SELECT COUNT(*) FROM kb_sources WHERE kb_slug = kt.slug)
                       + (SELECT COUNT(*) FROM kb_videos WHERE kb_slug = kt.slug) AS source_count
                FROM kb_topics kt
                WHERE kt.slug = ?
                """,
                (entity_id,),
            ).fetchone()
            if row is None:
                return {}
            return {
                "slug": str(row["slug"]),
                "evidence_tier": str(row["evidence_tier"]),
                "last_verified_at": str(row["last_verified_at"]),
                "review_after_days": int(row["review_after_days"]),
                "source_count": int(row["source_count"]),
            }

        if entity_type == "exercise":
            card = self._get_exercise_card_in_conn(conn, entity_id)
            if card is None:
                return {}
            return {
                "slug": card["slug"],
                "body_area": card["body_area"],
                "equipment": card["equipment"],
                "aliases": card["aliases"],
                "demo_videos": [
                    {
                        "citation": v["citation"],
                        "title": v["title"],
                        "chapter_title": v["chapter_title"],
                        "url": v["url"],
                        "is_trusted_channel": v["is_trusted_channel"],
                    }
                    for v in card["demo_videos"]
                ],
                "paper_count": card["paper_count"],
            }

        if entity_type == "video":
            vid = self._get_cached_video_in_conn(conn, entity_id)
            if vid is None:
                return {}
            matching_chapters = [
                {"time": ch["time"], "title": ch["title"], "url": ch["url"]}
                for ch in vid["chapters"]
                if any(tok in ch["title"].lower() for tok in tokens)
            ][:3]
            return {
                "video_id": vid["video_id"],
                "citation": format_youtube_citation(vid["video_id"]),
                "channel_title": vid["channel_title"],
                "is_trusted_channel": vid["is_trusted_channel"],
                "url": vid["url"],
                "chapters_count": len(vid["chapters"]),
                "matching_chapters": matching_chapters,
            }

        row = conn.execute(
            "SELECT pmid, doi, pub_year, pub_types, url FROM paper_cache WHERE cache_key = ?",
            (entity_id,),
        ).fetchone()
        if row is None:
            return {}
        pmid = row["pmid"]
        doi = row["doi"]
        return {
            "citation": format_canonical_citation(pmid, doi),
            "pub_year": str(row["pub_year"]),
            "pub_types": str(row["pub_types"]),
            "url": str(row["url"]) or canonical_paper_url(pmid=pmid, doi=doi),
        }

    def search_knowledge(
        self,
        query: str,
        *,
        scope: str = "all",
        limit: int = 8,
    ) -> list[KnowledgeSearchHit]:
        """Run BM25 full-text search across local Topic KBs, Exercise Cards, cached videos, and papers."""
        scope_key = scope.strip().lower() or "all"
        if scope_key not in _SEARCH_SCOPE_MAP:
            valid = ", ".join(("all", "topics", "exercises", "videos", "papers"))
            raise ValueError(f"Unsupported search scope '{scope}'. Choose one of: {valid}.")
        entity_types = _SEARCH_SCOPE_MAP[scope_key]

        tokens, and_query, or_query = _build_fts_queries(query)
        if not and_query:
            raise ValueError("Search query must contain at least one alphanumeric term.")

        clamped_limit = max(1, min(int(limit), 25))

        def _run_fts(conn: sqlite3.Connection, fts_expr: str) -> list[sqlite3.Row]:
            if entity_types is None:
                return conn.execute(
                    """
                    SELECT entity_type, entity_id, title,
                           snippet(knowledge_fts, 4, '', '', '...', 24) AS body_snippet,
                           snippet(knowledge_fts, 3, '', '', '...', 16) AS alias_snippet,
                           bm25(knowledge_fts, 0.0, 0.0, 5.0, 4.0, 1.0) AS rank
                    FROM knowledge_fts
                    WHERE knowledge_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_expr, clamped_limit),
                ).fetchall()

            placeholders = ", ".join("?" for _ in entity_types)
            return conn.execute(
                f"""
                SELECT entity_type, entity_id, title,
                       snippet(knowledge_fts, 4, '', '', '...', 24) AS body_snippet,
                       snippet(knowledge_fts, 3, '', '', '...', 16) AS alias_snippet,
                       bm25(knowledge_fts, 0.0, 0.0, 5.0, 4.0, 1.0) AS rank
                FROM knowledge_fts
                WHERE knowledge_fts MATCH ?
                  AND entity_type IN ({placeholders})
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_expr, *entity_types, clamped_limit),
            ).fetchall()

        with self._connect() as conn:
            rows = list(_run_fts(conn, and_query))
            if len(rows) < clamped_limit and or_query:
                seen_keys = {(str(r["entity_type"]), str(r["entity_id"])) for r in rows}
                for row in _run_fts(conn, or_query):
                    key = (str(row["entity_type"]), str(row["entity_id"]))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        rows.append(row)
                        if len(rows) >= clamped_limit:
                            break

            hits: list[KnowledgeSearchHit] = []
            for row in rows:
                etype = cast(SearchEntityType, str(row["entity_type"]))
                eid = str(row["entity_id"])
                snippet_text = (
                    str(row["body_snippet"] or "").strip()
                    or str(row["alias_snippet"] or "").strip()
                )
                metadata = self._enrich_search_hit_in_conn(
                    conn,
                    entity_type=etype,
                    entity_id=eid,
                    tokens=tokens,
                )
                hits.append(
                    {
                        "entity_type": etype,
                        "entity_id": eid,
                        "title": str(row["title"]),
                        "snippet": " ".join(snippet_text.split()),
                        "score": round(float(row["rank"]), 4),
                        "metadata": metadata,
                    }
                )
            return hits

    # ------------------------------------------------------------------
    # Progressive Disclosure Context Queries
    # ------------------------------------------------------------------

    def get_patient_overview(
        self,
        *,
        include_resolved: bool = False,
    ) -> list[PatientOverviewItem]:
        """Return a lean Tier-1 index of conditions without full plan markdown blobs.

        Always includes doctor precautions and equipment so cross-condition safety rules
        remain visible even when focusing on a single injury.
        """
        overview: list[PatientOverviewItem] = []
        with self._connect() as conn:
            conditions = self._list_conditions_in_conn(conn, include_resolved=include_resolved)
            for cond in conditions:
                cid = int(cond["id"])
                plan_row = conn.execute(
                    """
                    SELECT id, version, title, cited_sources_json, created_at
                    FROM plans
                    WHERE condition_id = ?
                    ORDER BY version DESC, id DESC
                    LIMIT 1
                    """,
                    (cid,),
                ).fetchone()
                plan_summary: PlanOverviewSummary | None = None
                if plan_row is not None:
                    cited = _parse_str_list(plan_row["cited_sources_json"])
                    plan_summary = {
                        "id": int(plan_row["id"]),
                        "version": int(plan_row["version"]),
                        "title": str(plan_row["title"]),
                        "cited_source_count": len(cited),
                        "created_at": str(plan_row["created_at"]),
                    }

                checkin_row = conn.execute(
                    """
                    SELECT created_at, pain_during, pain_24h, aggravating_factors
                    FROM checkins
                    WHERE condition_id = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                    """,
                    (cid,),
                ).fetchone()
                last_checkin = (
                    cast(LastCheckinSummary, dict(checkin_row)) if checkin_row is not None else None
                )

                overview.append(
                    {
                        "condition_id": cid,
                        "diagnosis": cond["diagnosis"],
                        "body_area": cond["body_area"],
                        "side": cond["side"],
                        "status": cond["status"],
                        "doctor_precautions": cond["doctor_precautions"],
                        "equipment": cond["equipment"],
                        "onset_notes": cond["onset_notes"],
                        "updated_at": cond["updated_at"],
                        "latest_plan": plan_summary,
                        "last_checkin": last_checkin,
                    }
                )
        return overview

    def get_condition_details(
        self,
        condition_id: int,
        *,
        recent_checkins: int = 5,
    ) -> ConditionDetails | None:
        """Return Tier-2 full details for a single condition (latest plan + recent check-ins)."""
        with self._connect() as conn:
            cond_row = conn.execute(
                "SELECT * FROM conditions WHERE id = ?",
                (condition_id,),
            ).fetchone()
            if cond_row is None:
                return None

            history_rows = conn.execute(
                """
                SELECT id, version, title, created_at
                FROM plans
                WHERE condition_id = ?
                ORDER BY version DESC, id DESC
                """,
                (condition_id,),
            ).fetchall()

            return {
                "condition": cast(ConditionRecord, dict(cond_row)),
                "latest_plan": self._get_latest_plan_in_conn(conn, condition_id),
                "plan_history": [cast(PlanVersionSummary, dict(r)) for r in history_rows],
                "recent_checkins": self._list_checkins_in_conn(
                    conn, condition_id, limit=max(1, recent_checkins)
                ),
            }

    # ------------------------------------------------------------------
    # Full Context Snapshot
    # ------------------------------------------------------------------

    def get_patient_snapshot(
        self,
        *,
        include_resolved: bool = False,
        recent_checkins_per_condition: int = 5,
    ) -> list[PatientSnapshotItem]:
        """Return conditions enriched with their latest plan and recent check-ins."""
        with self._connect() as conn:
            conditions = self._list_conditions_in_conn(conn, include_resolved=include_resolved)
            return [
                {
                    "condition": cond,
                    "latest_plan": self._get_latest_plan_in_conn(conn, int(cond["id"])),
                    "recent_checkins": self._list_checkins_in_conn(
                        conn, int(cond["id"]), limit=recent_checkins_per_condition
                    ),
                }
                for cond in conditions
            ]
