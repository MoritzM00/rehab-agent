"""Local SQLite persistence for durable rehab memory and cached literature."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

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
    ) -> dict[str, Any]:
        """Save a new versioned 2-pillar rehab plan for a condition."""
        now = _utc_now()
        sources = [s.strip() for s in (cited_sources or []) if s and s.strip()]

        with self._connect() as conn:
            cond = conn.execute(
                "SELECT id FROM conditions WHERE id = ?",
                (condition_id,),
            ).fetchone()
            if cond is None:
                raise ValueError(f"Condition ID {condition_id} not found.")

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
                    json.dumps(sources),
                    now,
                ),
            )
            conn.execute(
                "UPDATE conditions SET updated_at = ? WHERE id = ?",
                (now, condition_id),
            )
            assert cursor.lastrowid is not None
            row = conn.execute(
                "SELECT * FROM plans WHERE id = ?",
                (int(cursor.lastrowid),),
            ).fetchone()
            return self._hydrate_plan(dict(row))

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
            return self._hydrate_plan(dict(row)) if row else None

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
            return [self._hydrate_plan(dict(r)) for r in rows]

    @staticmethod
    def _hydrate_plan(row: dict[str, Any]) -> dict[str, Any]:
        raw = row.pop("cited_sources_json", "[]")
        try:
            row["cited_sources"] = json.loads(raw)
        except json.JSONDecodeError:
            row["cited_sources"] = []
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
