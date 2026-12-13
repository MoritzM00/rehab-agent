"""Versioned SQLite DDL definitions for rehab-agent local storage."""

from __future__ import annotations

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
