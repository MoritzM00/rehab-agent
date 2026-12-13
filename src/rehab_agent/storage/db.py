"""Local SQLite persistence for durable rehab memory and cached literature."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from rehab_agent.storage.schema import SCHEMA_SQL, SCHEMA_V2_SQL, SCHEMA_VERSION
from rehab_agent.utils.fs import ensure_private_file
from rehab_agent.utils.identifiers import format_canonical_citation, parse_identifier
from rehab_agent.utils.time import utc_now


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
        now = utc_now()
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

    @staticmethod
    def _list_conditions_in_conn(
        conn: sqlite3.Connection,
        *,
        include_resolved: bool = False,
    ) -> list[dict[str, Any]]:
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

    def list_conditions(self, *, include_resolved: bool = False) -> list[dict[str, Any]]:
        """List stored conditions, newest updates first."""
        with self._connect() as conn:
            return self._list_conditions_in_conn(conn, include_resolved=include_resolved)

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
        now = utc_now()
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

    def _get_latest_plan_in_conn(
        self,
        conn: sqlite3.Connection,
        condition_id: int,
    ) -> dict[str, Any] | None:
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

    def get_latest_plan(self, condition_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._get_latest_plan_in_conn(conn, condition_id)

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

        now = utc_now()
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

    @staticmethod
    def _list_checkins_in_conn(
        conn: sqlite3.Connection,
        condition_id: int | None = None,
        *,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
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

    def list_checkins(
        self,
        condition_id: int | None = None,
        *,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return self._list_checkins_in_conn(conn, condition_id, limit=limit)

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

        now = utc_now()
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
        overview: list[dict[str, Any]] = []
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
                "condition": dict(cond_row),
                "latest_plan": self._get_latest_plan_in_conn(conn, condition_id),
                "plan_history": [dict(r) for r in history_rows],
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
    ) -> list[dict[str, Any]]:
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
