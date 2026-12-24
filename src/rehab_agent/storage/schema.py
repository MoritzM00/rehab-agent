"""Versioned SQLite DDL definitions for rehab-agent local storage."""

from __future__ import annotations

SCHEMA_VERSION = 13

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

SCHEMA_V3_SQL = """
CREATE TABLE IF NOT EXISTS trusted_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    handle TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    focus TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS video_cache (
    video_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    channel_id TEXT NOT NULL DEFAULT '',
    channel_title TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    duration_seconds INTEGER,
    description TEXT NOT NULL DEFAULT '',
    chapters_json TEXT NOT NULL DEFAULT '[]',
    transcript TEXT NOT NULL DEFAULT '',
    transcript_language TEXT NOT NULL DEFAULT '',
    extracted_citations_json TEXT NOT NULL DEFAULT '[]',
    url TEXT NOT NULL,
    is_trusted_channel INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_videos (
    kb_slug TEXT NOT NULL,
    video_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kb_slug, video_id),
    FOREIGN KEY (kb_slug) REFERENCES kb_topics(slug) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES video_cache(video_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plan_videos (
    plan_id INTEGER NOT NULL,
    video_id TEXT NOT NULL,
    PRIMARY KEY (plan_id, video_id),
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES video_cache(video_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_trusted_channels_channel_id ON trusted_channels(channel_id);
CREATE INDEX IF NOT EXISTS idx_video_cache_channel_id ON video_cache(channel_id);
CREATE INDEX IF NOT EXISTS idx_kb_videos_video_id ON kb_videos(video_id);
CREATE INDEX IF NOT EXISTS idx_plan_videos_video_id ON plan_videos(video_id);
"""

SCHEMA_V6_SQL = """
CREATE TABLE IF NOT EXISTS exercise_cards (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    body_area TEXT NOT NULL DEFAULT '',
    target_tissues TEXT NOT NULL DEFAULT '',
    movement_pattern TEXT NOT NULL DEFAULT '',
    equipment TEXT NOT NULL DEFAULT '',
    why_it_helps TEXT NOT NULL DEFAULT '',
    cues_json TEXT NOT NULL DEFAULT '[]',
    regressions_json TEXT NOT NULL DEFAULT '[]',
    progressions_json TEXT NOT NULL DEFAULT '[]',
    precautions TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exercise_videos (
    exercise_slug TEXT NOT NULL,
    video_id TEXT NOT NULL,
    start_seconds INTEGER NOT NULL DEFAULT 0,
    chapter_title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (exercise_slug, video_id, start_seconds),
    FOREIGN KEY (exercise_slug) REFERENCES exercise_cards(slug) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES video_cache(video_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS exercise_papers (
    exercise_slug TEXT NOT NULL,
    paper_cache_key TEXT NOT NULL,
    PRIMARY KEY (exercise_slug, paper_cache_key),
    FOREIGN KEY (exercise_slug) REFERENCES exercise_cards(slug) ON DELETE CASCADE,
    FOREIGN KEY (paper_cache_key) REFERENCES paper_cache(cache_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_exercise_cards_body_area ON exercise_cards(body_area);
CREATE INDEX IF NOT EXISTS idx_exercise_videos_video_id ON exercise_videos(video_id);
CREATE INDEX IF NOT EXISTS idx_exercise_papers_paper_key ON exercise_papers(paper_cache_key);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    entity_type UNINDEXED,
    entity_id UNINDEXED,
    title,
    aliases,
    body,
    tokenize='porter unicode61'
);
"""

SCHEMA_V7_STATEMENTS: tuple[str, ...] = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_plans_condition_version ON plans(condition_id, version);",
    "CREATE INDEX IF NOT EXISTS idx_plans_condition_latest ON plans(condition_id, version DESC, id DESC);",
    "CREATE INDEX IF NOT EXISTS idx_checkins_condition_latest ON checkins(condition_id, created_at DESC, id DESC);",
    "CREATE INDEX IF NOT EXISTS idx_paper_cache_pmcid ON paper_cache(pmcid) WHERE pmcid != '';",
    "CREATE INDEX IF NOT EXISTS idx_trusted_channels_handle ON trusted_channels(handle COLLATE NOCASE) WHERE handle != '';",
)


def split_sql_statements(script: str) -> tuple[str, ...]:
    """Split a DDL SQL script into individual statements without using executescript()."""
    statements: list[str] = []
    buf: list[str] = []
    in_single_quote = False
    idx = 0
    length = len(script)

    while idx < length:
        ch = script[idx]
        if ch == "'":
            buf.append(ch)
            if in_single_quote and idx + 1 < length and script[idx + 1] == "'":
                buf.append(script[idx + 1])
                idx += 2
                continue
            in_single_quote = not in_single_quote
        elif ch == ";" and not in_single_quote:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt + ";")
            buf.clear()
        else:
            buf.append(ch)
        idx += 1

    trailing = "".join(buf).strip()
    if trailing:
        statements.append(trailing + ";")
    return tuple(statements)


SCHEMA_V10_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS plan_drafts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT NOT NULL UNIQUE,
        condition_id INTEGER NOT NULL REFERENCES conditions(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        understanding_md TEXT NOT NULL,
        action_plan_md TEXT NOT NULL,
        phases_json TEXT NOT NULL,
        cited_sources_json TEXT NOT NULL,
        paper_entries_json TEXT NOT NULL,
        video_ids_json TEXT NOT NULL,
        input_fingerprint TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plan_audits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        draft_id INTEGER NOT NULL REFERENCES plan_drafts(id) ON DELETE CASCADE,
        attempt INTEGER NOT NULL CHECK (attempt > 0),
        verifier_version TEXT NOT NULL,
        model_id TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN (
            'passed', 'passed_with_warnings', 'rejected', 'invalid_response',
            'error_fail_open', 'error_fail_closed', 'cancelled'
        )),
        critical_violations_json TEXT NOT NULL,
        warnings_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (draft_id, attempt),
        CHECK ((status = 'rejected') = (critical_violations_json != '[]')),
        CHECK (status != 'passed' OR warnings_json = '[]')
    )
    """,
    *(
        f"""CREATE TRIGGER IF NOT EXISTS {table}_immutable
            BEFORE UPDATE ON {table}
            BEGIN SELECT RAISE(ABORT, 'Immutable verification history'); END"""
        for table in ("plan_drafts", "plan_audits")
    ),
    *(
        f"""CREATE TRIGGER IF NOT EXISTS {table}_no_delete
            BEFORE DELETE ON {table}
            WHEN EXISTS (SELECT 1 FROM {parent} WHERE id = OLD.{key})
            BEGIN SELECT RAISE(ABORT, 'Immutable verification history'); END"""
        for table, parent, key in (
            ("plan_drafts", "conditions", "condition_id"),
            ("plan_audits", "plan_drafts", "draft_id"),
        )
    ),
)

SCHEMA_V11_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS plan_activations (
        plan_id INTEGER PRIMARY KEY REFERENCES plans(id) ON DELETE CASCADE,
        draft_id INTEGER NOT NULL UNIQUE,
        attempt INTEGER NOT NULL,
        FOREIGN KEY (draft_id, attempt) REFERENCES plan_audits(draft_id, attempt)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE VIEW IF NOT EXISTS plan_versions AS
    SELECT p.*, COALESCE(a.status, 'unknown') AS audit_status,
           CASE WHEN EXISTS (
               SELECT 1 FROM plans newer WHERE newer.condition_id = p.condition_id
               AND newer.version > p.version
           ) THEN 'superseded' ELSE 'active' END AS state
    FROM plans p
    LEFT JOIN plan_activations x ON x.plan_id = p.id
    LEFT JOIN plan_audits a ON a.draft_id = x.draft_id AND a.attempt = x.attempt
    """,
    """
    CREATE VIEW IF NOT EXISTS draft_states AS
    SELECT d.id, d.condition_id, d.input_fingerprint, a.attempt, a.status, x.plan_id,
           CASE WHEN x.plan_id IS NOT NULL THEN v.state
                WHEN a.status = 'rejected' THEN 'rejected'
                WHEN a.status = 'cancelled' THEN 'cancelled'
                ELSE 'pending' END AS state
    FROM plan_drafts d
    LEFT JOIN plan_audits a ON a.draft_id = d.id AND a.attempt = (
        SELECT MAX(attempt) FROM plan_audits WHERE draft_id = d.id
    )
    LEFT JOIN plan_activations x ON x.draft_id = d.id
    LEFT JOIN plan_versions v ON v.id = x.plan_id
    """,
)

SCHEMA_V12_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS exercise_edges (
        source_slug TEXT NOT NULL REFERENCES exercise_cards(slug) ON DELETE CASCADE,
        target_slug TEXT NOT NULL REFERENCES exercise_cards(slug) ON DELETE CASCADE,
        relationship TEXT NOT NULL CHECK (relationship IN (
            'progression', 'regression', 'equivalent', 'equipment'
        )),
        rationale TEXT NOT NULL CHECK (length(trim(rationale)) > 0),
        CHECK (source_slug != target_slug),
        PRIMARY KEY (source_slug, target_slug, relationship)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_exercise_edges_target ON exercise_edges(target_slug)",
)


SCHEMA_V13_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS plan_clarifications (
        condition_id INTEGER PRIMARY KEY REFERENCES conditions(id) ON DELETE CASCADE,
        token TEXT NOT NULL UNIQUE,
        inputs_json TEXT NOT NULL
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS clear_plan_clarification
    AFTER INSERT ON plans
    BEGIN
        DELETE FROM plan_clarifications WHERE condition_id = NEW.condition_id;
    END
    """,
)
