"""Local SQLite persistence for durable rehab memory and cached literature."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rehab_agent.identifiers import format_canonical_citation, parse_identifier

SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conditions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    diagnosis TEXT NOT NULL,
    body_area TEXT NOT NULL,
    side TEXT NOT NULL DEFAULT 'unspecified',
    onset_notes TEXT NOT NULL DEFAULT '',
    doctor_precautions TEXT NOT NULL DEFAULT '',
    equipment TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    condition_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    understanding_md TEXT NOT NULL,
    action_plan_md TEXT NOT NULL,
    cited_sources_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    FOREIGN KEY (condition_id) REFERENCES conditions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    condition_id INTEGER NOT NULL,
    pain_during INTEGER,
    pain_24h INTEGER,
    completed_summary TEXT NOT NULL DEFAULT '',
    aggravating_factors TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (condition_id) REFERENCES conditions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS paper_cache (
    cache_key TEXT PRIMARY KEY,
    pmid TEXT,
    doi TEXT,
    title TEXT NOT NULL,
    authors TEXT NOT NULL DEFAULT '',
    journal TEXT NOT NULL DEFAULT '',
    pub_year TEXT NOT NULL DEFAULT '',
    pub_types TEXT NOT NULL DEFAULT '',
    abstract TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_plans_condition_id ON plans(condition_id);
CREATE INDEX IF NOT EXISTS idx_checkins_condition_id ON checkins(condition_id);
CREATE INDEX IF NOT EXISTS idx_paper_cache_pmid ON paper_cache(pmid);
CREATE INDEX IF NOT EXISTS idx_paper_cache_doi ON paper_cache(doi);
"""

SCHEMA_V2_SQL = """
CREATE TABLE IF NOT EXISTS kb_topics (
    slug TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    file_path TEXT NOT NULL,
    evidence_tier TEXT NOT NULL DEFAULT 'general_literature',
    review_after_days INTEGER NOT NULL DEFAULT 180,
    revision INTEGER NOT NULL DEFAULT 1,
    last_verified_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_sources (
    kb_slug TEXT NOT NULL,
    paper_cache_key TEXT NOT NULL,
    key_takeaway TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (kb_slug, paper_cache_key),
    FOREIGN KEY (kb_slug) REFERENCES kb_topics(slug) ON DELETE CASCADE,
    FOREIGN KEY (paper_cache_key) REFERENCES paper_cache(cache_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plan_sources (
    plan_id INTEGER NOT NULL,
    paper_cache_key TEXT NOT NULL,
    PRIMARY KEY (plan_id, paper_cache_key),
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE CASCADE,
    FOREIGN KEY (paper_cache_key) REFERENCES paper_cache(cache_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kb_sources_paper_key ON kb_sources(paper_cache_key);
CREATE INDEX IF NOT EXISTS idx_plan_sources_paper_key ON plan_sources(paper_cache_key);
"""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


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
        if self.db_path.exists():
            self.db_path.chmod(0o600)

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
        if current_version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {current_version} is newer than supported "
                f"version {SCHEMA_VERSION}."
            )

    # ------------------------------------------------------------------
    # Conditions (doctor-diagnosed issues)
    # ------------------------------------------------------------------

    def upsert_condition(
        self,
        *,
        diagnosis: str,
        body_area: str,
        side: str = "unspecified",
        onset_notes: str = "",
        doctor_precautions: str = "",
        equipment: str = "",
        status: str = "active",
        condition_id: int | None = None,
    ) -> dict[str, Any]:
        """Insert a new condition or update an existing one by ID."""
        now = _utc_now()
        clean_side = side.strip().lower() or "unspecified"
        clean_status = status.strip().lower() or "active"

        with self._connect() as conn:
            if condition_id is not None:
                existing = conn.execute(
                    "SELECT id FROM conditions WHERE id = ?",
                    (condition_id,),
                ).fetchone()
                if existing is None:
                    raise ValueError(f"Condition ID {condition_id} not found.")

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
                        diagnosis.strip(),
                        body_area.strip(),
                        clean_side,
                        onset_notes.strip(),
                        doctor_precautions.strip(),
                        equipment.strip(),
                        clean_status,
                        now,
                        condition_id,
                    ),
                )
                row_id = condition_id
            else:
                cursor = conn.execute(
                    """
                    INSERT INTO conditions (
                        diagnosis, body_area, side, onset_notes,
                        doctor_precautions, equipment, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        diagnosis.strip(),
                        body_area.strip(),
                        clean_side,
                        onset_notes.strip(),
                        doctor_precautions.strip(),
                        equipment.strip(),
                        clean_status,
                        now,
                        now,
                    ),
                )
                assert cursor.lastrowid is not None
                row_id = int(cursor.lastrowid)

            row = conn.execute("SELECT * FROM conditions WHERE id = ?", (row_id,)).fetchone()
            return dict(row)

    def list_conditions(self, *, include_resolved: bool = False) -> list[dict[str, Any]]:
        """List stored conditions, newest updates first."""
        with self._connect() as conn:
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
            return [dict(r) for r in rows]

    def get_condition(self, condition_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM conditions WHERE id = ?",
                (condition_id,),
            ).fetchone()
            return dict(row) if row else None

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
    ) -> dict[str, Any]:
        """Save a new versioned 2-pillar rehab plan for a condition.

        When require_verified_sources is True, every provided identifier in cited_sources
        must match a paper already stored in paper_cache (empty list is allowed).
        """
        now = _utc_now()
        raw_sources = [s.strip() for s in (cited_sources or []) if s and s.strip()]

        with self._connect() as conn:
            cond = conn.execute(
                "SELECT id FROM conditions WHERE id = ?",
                (condition_id,),
            ).fetchone()
            if cond is None:
                raise ValueError(f"Condition ID {condition_id} not found.")

            verified_papers, unverified = self._resolve_verified_papers_in_conn(conn, raw_sources)
            if require_verified_sources and unverified:
                joined = ", ".join(unverified)
                raise ValueError(
                    f"Unverified cited_sources (not found in local paper_cache): {joined}. "
                    "Retrieve and verify each source with search_pubmed or fetch_paper_details first."
                )

            if verified_papers and not unverified:
                stored_sources = [
                    format_canonical_citation(p.get("pmid"), p.get("doi")) for p in verified_papers
                ]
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
                    title.strip(),
                    understanding_md.strip(),
                    action_plan_md.strip(),
                    json.dumps(stored_sources),
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            plan_id = int(cursor.lastrowid)

            for paper in verified_papers:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO plan_sources (plan_id, paper_cache_key)
                    VALUES (?, ?)
                    """,
                    (plan_id, paper["cache_key"]),
                )

            conn.execute(
                "UPDATE conditions SET updated_at = ? WHERE id = ?",
                (now, condition_id),
            )
            row = conn.execute(
                "SELECT * FROM plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
            return self._hydrate_plan(dict(row), conn)

    def get_latest_plan(self, condition_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM plans
                WHERE condition_id = ?
                ORDER BY version DESC, id DESC
                LIMIT 1
                """,
                (condition_id,),
            ).fetchone()
            return self._hydrate_plan(dict(row), conn) if row else None

    def list_plans(self, condition_id: int | None = None) -> list[dict[str, Any]]:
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
            return [self._hydrate_plan(dict(r), conn) for r in rows]

    @staticmethod
    def _hydrate_plan(
        row: dict[str, Any],
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        raw = row.pop("cited_sources_json", "[]")
        try:
            row["cited_sources"] = json.loads(raw)
        except json.JSONDecodeError:
            row["cited_sources"] = []

        if conn is not None and row.get("id") is not None:
            linked = conn.execute(
                """
                SELECT pc.cache_key, pc.pmid, pc.doi, pc.title, pc.authors,
                       pc.journal, pc.pub_year, pc.pub_types, pc.url
                FROM plan_sources ps
                JOIN paper_cache pc ON pc.cache_key = ps.paper_cache_key
                WHERE ps.plan_id = ?
                ORDER BY pc.pub_year DESC, pc.cache_key ASC
                """,
                (row["id"],),
            ).fetchall()
            row["verified_sources"] = [dict(r) for r in linked]
        else:
            row["verified_sources"] = []
        return row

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
    ) -> dict[str, Any]:
        """Log a workout or symptom check-in for an existing condition."""
        for label, score in (("pain_during", pain_during), ("pain_24h", pain_24h)):
            if score is not None and not (0 <= score <= 10):
                raise ValueError(f"{label} must be between 0 and 10 (got {score}).")

        now = _utc_now()
        with self._connect() as conn:
            cond = conn.execute(
                "SELECT id FROM conditions WHERE id = ?",
                (condition_id,),
            ).fetchone()
            if cond is None:
                raise ValueError(f"Condition ID {condition_id} not found.")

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
            return dict(row)

    def list_checkins(
        self,
        condition_id: int | None = None,
        *,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if condition_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM checkins
                    WHERE condition_id = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (condition_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM checkins
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Paper Cache (PubMed / Crossref literature cache)
    # ------------------------------------------------------------------

    def cache_paper(self, paper: dict[str, Any]) -> None:
        """Store or refresh a retrieved scientific paper in local SQLite cache."""
        pmid = (paper.get("pmid") or "").strip() or None
        doi = (paper.get("doi") or "").strip().lower() or None
        cache_key = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else "")
        if not cache_key:
            return

        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_cache (
                    cache_key, pmid, doi, title, authors, journal,
                    pub_year, pub_types, abstract, url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    pmid = COALESCE(excluded.pmid, paper_cache.pmid),
                    doi = COALESCE(excluded.doi, paper_cache.doi),
                    title = excluded.title,
                    authors = excluded.authors,
                    journal = excluded.journal,
                    pub_year = excluded.pub_year,
                    pub_types = excluded.pub_types,
                    abstract = CASE
                        WHEN excluded.abstract != '' THEN excluded.abstract
                        ELSE paper_cache.abstract
                    END,
                    url = excluded.url,
                    fetched_at = excluded.fetched_at
                """,
                (
                    cache_key,
                    pmid,
                    doi,
                    (paper.get("title") or "").strip(),
                    (paper.get("authors") or "").strip(),
                    (paper.get("journal") or "").strip(),
                    str(paper.get("pub_year") or "").strip(),
                    (paper.get("pub_types") or "").strip(),
                    (paper.get("abstract") or "").strip(),
                    (paper.get("url") or "").strip(),
                    now,
                ),
            )

    def get_cached_paper(
        self,
        *,
        pmid: str | None = None,
        doi: str | None = None,
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._get_cached_paper_in_conn(conn, pmid=pmid, doi=doi)

    @staticmethod
    def _get_cached_paper_in_conn(
        conn: sqlite3.Connection,
        *,
        pmid: str | None = None,
        doi: str | None = None,
    ) -> dict[str, Any] | None:
        if pmid:
            row = conn.execute(
                "SELECT * FROM paper_cache WHERE pmid = ? LIMIT 1",
                (pmid.strip(),),
            ).fetchone()
            if row:
                return dict(row)
        if doi:
            row = conn.execute(
                "SELECT * FROM paper_cache WHERE LOWER(doi) = LOWER(?) LIMIT 1",
                (doi.strip(),),
            ).fetchone()
            if row:
                return dict(row)
        return None

    def _resolve_verified_papers_in_conn(
        self,
        conn: sqlite3.Connection,
        identifiers: list[str],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Resolve raw PMID/DOI identifiers against paper_cache, preserving order."""
        verified: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        unverified: list[str] = []

        for raw in identifiers:
            clean = raw.strip()
            if not clean:
                continue
            parsed = parse_identifier(clean)
            if parsed is None:
                unverified.append(clean)
                continue
            id_type, clean_id = parsed
            paper = (
                self._get_cached_paper_in_conn(conn, pmid=clean_id)
                if id_type == "pmid"
                else self._get_cached_paper_in_conn(conn, doi=clean_id)
            )
            if paper is None:
                unverified.append(clean)
                continue
            key = str(paper["cache_key"])
            if key not in seen_keys:
                seen_keys.add(key)
                verified.append(paper)

        return verified, unverified

    def resolve_verified_papers(
        self,
        identifiers: list[str],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return (verified_papers, unverified_raw_identifiers) using local paper_cache."""
        with self._connect() as conn:
            return self._resolve_verified_papers_in_conn(conn, identifiers)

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
    ) -> dict[str, Any]:
        """Insert or update a KB topic row and replace its linked verified sources."""
        now = _utc_now()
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

            result = self._get_kb_topic_in_conn(conn, slug)
            assert result is not None
            return result

    @staticmethod
    def _get_kb_topic_in_conn(conn: sqlite3.Connection, slug: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM kb_topics WHERE slug = ?",
            (slug,),
        ).fetchone()
        if row is None:
            return None
        record = dict(row)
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
        record["sources"] = [dict(r) for r in src_rows]
        record["source_count"] = len(record["sources"])
        return record

    def get_kb_topic(self, slug: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._get_kb_topic_in_conn(conn, slug)

    def list_kb_topics(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT kt.*, COUNT(ks.paper_cache_key) AS source_count
                FROM kb_topics kt
                LEFT JOIN kb_sources ks ON ks.kb_slug = kt.slug
                GROUP BY kt.slug
                ORDER BY kt.updated_at DESC, kt.slug ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_kb_topic(self, slug: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM kb_topics WHERE slug = ?", (slug,))
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Progressive Disclosure Context Queries
    # ------------------------------------------------------------------

    def get_patient_overview(
        self,
        *,
        include_resolved: bool = False,
    ) -> list[dict[str, Any]]:
        """Return a lean Tier-1 index of conditions without full plan markdown blobs.

        Always includes doctor precautions and equipment so cross-condition safety rules
        remain visible even when focusing on a single injury.
        """
        conditions = self.list_conditions(include_resolved=include_resolved)
        overview: list[dict[str, Any]] = []
        with self._connect() as conn:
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
                plan_summary: dict[str, Any] | None = None
                if plan_row is not None:
                    try:
                        cited = json.loads(plan_row["cited_sources_json"] or "[]")
                    except json.JSONDecodeError:
                        cited = []
                    plan_summary = {
                        "id": int(plan_row["id"]),
                        "version": int(plan_row["version"]),
                        "title": plan_row["title"],
                        "cited_source_count": len(cited),
                        "created_at": plan_row["created_at"],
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
                last_checkin = dict(checkin_row) if checkin_row is not None else None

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
    ) -> dict[str, Any] | None:
        """Return Tier-2 full details for a single condition (latest plan + recent check-ins)."""
        cond = self.get_condition(condition_id)
        if cond is None:
            return None

        with self._connect() as conn:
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
            "condition": cond,
            "latest_plan": self.get_latest_plan(condition_id),
            "plan_history": [dict(r) for r in history_rows],
            "recent_checkins": self.list_checkins(condition_id, limit=max(1, recent_checkins)),
        }

    # ------------------------------------------------------------------
    # Full Context Snapshot
    # ------------------------------------------------------------------

    def get_patient_snapshot(
        self,
        *,
        include_resolved: bool = False,
        recent_checkins_per_condition: int = 5,
    ) -> list[dict[str, Any]]:
        """Return conditions enriched with their latest plan and recent check-ins."""
        conditions = self.list_conditions(include_resolved=include_resolved)
        enriched: list[dict[str, Any]] = []
        for cond in conditions:
            cid = int(cond["id"])
            enriched.append(
                {
                    "condition": cond,
                    "latest_plan": self.get_latest_plan(cid),
                    "recent_checkins": self.list_checkins(cid, limit=recent_checkins_per_condition),
                }
            )
        return enriched
