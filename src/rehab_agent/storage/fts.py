"""SQLite FTS5 indexing, full O(N) rebuild, and defensive JSON row parsers."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from rehab_agent.storage.models import (
    ExerciseCardRecord,
    PaperRecord,
    SearchEntityType,
    VideoChapter,
    VideoRecord,
)


def clean_str_list(items: list[str] | None) -> list[str]:
    """Normalize whitespace and deduplicate a list of strings case-insensitively."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        val = " ".join(str(raw).split()).strip()
        if val and val.lower() not in seen:
            seen.add(val.lower())
            cleaned.append(val)
    return cleaned


def parse_str_list(raw: str | None) -> list[str]:
    """Decode a JSON string list column defensively."""
    try:
        parsed = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


def parse_chapters(raw: str | None) -> list[VideoChapter]:
    """Decode a JSON video chapters column defensively without crashing on bad fields."""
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
        raw_seconds = item.get("seconds", 0)
        if raw_seconds is None or isinstance(raw_seconds, bool):
            seconds = 0
        else:
            try:
                seconds = int(raw_seconds)
            except (ValueError, TypeError):
                seconds = 0
        chapters.append(
            {
                "time": str(item.get("time", "")),
                "seconds": seconds,
                "title": str(item.get("title", "")),
                "url": str(item.get("url", "")),
            }
        )
    return chapters


def upsert_fts_in_conn(
    conn: sqlite3.Connection,
    *,
    entity_type: SearchEntityType,
    entity_id: str,
    title: str,
    aliases: str,
    body: str,
    skip_delete: bool = False,
) -> None:
    """Insert or replace a single entity row in knowledge_fts."""
    if not skip_delete:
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


def delete_fts_in_conn(
    conn: sqlite3.Connection,
    *,
    entity_type: SearchEntityType,
    entity_id: str,
) -> None:
    """Remove an entity row from knowledge_fts."""
    conn.execute(
        "DELETE FROM knowledge_fts WHERE entity_type = ? AND entity_id = ?",
        (entity_type, entity_id),
    )


def index_paper_fields_in_conn(
    conn: sqlite3.Connection,
    *,
    cache_key: str,
    pmid: str,
    doi: str,
    pmcid: str,
    title: str,
    journal: str,
    pub_year: str,
    pub_types: str,
    abstract: str,
    skip_delete: bool = False,
) -> None:
    """Index selected bibliographic paper fields into knowledge_fts."""
    if not cache_key:
        return
    aliases = " ".join(part for part in (pub_types, journal, pub_year, pmid, doi, pmcid) if part)
    upsert_fts_in_conn(
        conn,
        entity_type="paper",
        entity_id=cache_key,
        title=title,
        aliases=aliases,
        body=abstract,
        skip_delete=skip_delete,
    )


def index_paper_in_conn(
    conn: sqlite3.Connection,
    paper: PaperRecord,
    *,
    skip_delete: bool = False,
) -> None:
    """Index a PaperRecord into knowledge_fts."""
    cache_key = str(paper.get("cache_key") or "")
    pmid = (paper.get("pmid") or "").strip()
    doi = (paper.get("doi") or "").strip().lower()
    if not cache_key:
        cache_key = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else "")
    index_paper_fields_in_conn(
        conn,
        cache_key=cache_key,
        pmid=pmid,
        doi=doi,
        pmcid=(paper.get("pmcid") or "").strip(),
        title=paper.get("title") or "",
        journal=paper.get("journal") or "",
        pub_year=paper.get("pub_year") or "",
        pub_types=paper.get("pub_types") or "",
        abstract=paper.get("abstract") or "",
        skip_delete=skip_delete,
    )


def index_video_fields_in_conn(
    conn: sqlite3.Connection,
    *,
    video_id: str,
    title: str,
    channel_title: str,
    description: str,
    chapters: list[VideoChapter],
    skip_delete: bool = False,
) -> None:
    """Index selected video metadata and chapter titles into knowledge_fts."""
    chapter_titles = " ".join(ch["title"] for ch in chapters if ch["title"])
    aliases = " ".join(part for part in (channel_title, chapter_titles, video_id) if part)
    upsert_fts_in_conn(
        conn,
        entity_type="video",
        entity_id=video_id,
        title=title,
        aliases=aliases,
        body=description,
        skip_delete=skip_delete,
    )


def index_video_in_conn(
    conn: sqlite3.Connection,
    video: VideoRecord,
    *,
    skip_delete: bool = False,
) -> None:
    """Index a VideoRecord into knowledge_fts."""
    index_video_fields_in_conn(
        conn,
        video_id=video["video_id"],
        title=video["title"],
        channel_title=video["channel_title"],
        description=video["description"],
        chapters=video["chapters"],
        skip_delete=skip_delete,
    )


def index_exercise_fields_in_conn(
    conn: sqlite3.Connection,
    *,
    slug: str,
    name: str,
    aliases_list: list[str],
    body_area: str,
    target_tissues: str,
    movement_pattern: str,
    equipment: str,
    why_it_helps: str,
    cues: list[str],
    regressions: list[str],
    progressions: list[str],
    precautions: str,
    skip_delete: bool = False,
) -> None:
    """Index Exercise Card text fields into knowledge_fts."""
    aliases = " ".join(
        part
        for part in (
            slug.replace("-", " "),
            *aliases_list,
            body_area,
            target_tissues,
            movement_pattern,
            equipment,
        )
        if part
    )
    body = " ".join(
        part for part in (why_it_helps, *cues, *regressions, *progressions, precautions) if part
    )
    upsert_fts_in_conn(
        conn,
        entity_type="exercise",
        entity_id=slug,
        title=name,
        aliases=aliases,
        body=body,
        skip_delete=skip_delete,
    )


def index_exercise_in_conn(
    conn: sqlite3.Connection,
    card: ExerciseCardRecord,
    *,
    skip_delete: bool = False,
) -> None:
    """Index an ExerciseCardRecord into knowledge_fts."""
    index_exercise_fields_in_conn(
        conn,
        slug=card["slug"],
        name=card["name"],
        aliases_list=card["aliases"],
        body_area=card["body_area"],
        target_tissues=card["target_tissues"],
        movement_pattern=card["movement_pattern"],
        equipment=card["equipment"],
        why_it_helps=card["why_it_helps"],
        cues=card["cues"],
        regressions=card["regressions"],
        progressions=card["progressions"],
        precautions=card["precautions"],
        skip_delete=skip_delete,
    )


def index_kb_topic_in_conn(
    conn: sqlite3.Connection,
    *,
    slug: str,
    topic: str,
    file_path: str,
    body_text: str | None = None,
    kb_dir: Path | None = None,
    skip_delete: bool = False,
) -> None:
    """Index a Topic KB into knowledge_fts, reading disk safely within kb_dir when needed."""
    resolved_body = body_text
    if resolved_body is None:
        from rehab_agent.storage.kb.format import (
            extract_kb_indexable_body,
            resolve_confined_kb_path,
        )

        resolved_path = (
            resolve_confined_kb_path(kb_dir, slug, file_path) if kb_dir is not None else None
        )
        if resolved_path is not None:
            try:
                resolved_body = extract_kb_indexable_body(resolved_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                resolved_body = ""
        else:
            resolved_body = ""
    upsert_fts_in_conn(
        conn,
        entity_type="topic",
        entity_id=slug,
        title=topic,
        aliases=slug.replace("-", " "),
        body=resolved_body,
        skip_delete=skip_delete,
    )


def rebuild_search_index_in_conn(
    conn: sqlite3.Connection,
    *,
    kb_dir: Path | None = None,
) -> dict[str, int]:
    """Rebuild knowledge_fts in O(N) without loading full_text or transcript blobs."""
    conn.execute("DELETE FROM knowledge_fts;")
    counts = {"topics": 0, "exercises": 0, "videos": 0, "papers": 0}

    for row in conn.execute("SELECT slug, topic, file_path FROM kb_topics"):
        index_kb_topic_in_conn(
            conn,
            slug=str(row["slug"]),
            topic=str(row["topic"]),
            file_path=str(row["file_path"]),
            kb_dir=kb_dir,
            skip_delete=True,
        )
        counts["topics"] += 1

    exercise_rows = conn.execute(
        """
        SELECT slug, name, aliases_json, body_area, target_tissues, movement_pattern,
               equipment, why_it_helps, cues_json, regressions_json, progressions_json, precautions
        FROM exercise_cards
        """
    )
    for row in exercise_rows:
        index_exercise_fields_in_conn(
            conn,
            slug=str(row["slug"]),
            name=str(row["name"]),
            aliases_list=parse_str_list(row["aliases_json"]),
            body_area=str(row["body_area"]),
            target_tissues=str(row["target_tissues"]),
            movement_pattern=str(row["movement_pattern"]),
            equipment=str(row["equipment"]),
            why_it_helps=str(row["why_it_helps"]),
            cues=parse_str_list(row["cues_json"]),
            regressions=parse_str_list(row["regressions_json"]),
            progressions=parse_str_list(row["progressions_json"]),
            precautions=str(row["precautions"]),
            skip_delete=True,
        )
        counts["exercises"] += 1

    video_rows = conn.execute(
        "SELECT video_id, title, channel_title, description, chapters_json FROM video_cache"
    )
    for row in video_rows:
        index_video_fields_in_conn(
            conn,
            video_id=str(row["video_id"]),
            title=str(row["title"]),
            channel_title=str(row["channel_title"]),
            description=str(row["description"]),
            chapters=parse_chapters(row["chapters_json"]),
            skip_delete=True,
        )
        counts["videos"] += 1

    paper_rows = conn.execute(
        """
        SELECT cache_key, pmid, doi, pmcid, title, journal, pub_year, pub_types, abstract
        FROM paper_cache
        """
    )
    for row in paper_rows:
        index_paper_fields_in_conn(
            conn,
            cache_key=str(row["cache_key"]),
            pmid=str(row["pmid"] or ""),
            doi=str(row["doi"] or ""),
            pmcid=str(row["pmcid"] or ""),
            title=str(row["title"]),
            journal=str(row["journal"]),
            pub_year=str(row["pub_year"]),
            pub_types=str(row["pub_types"]),
            abstract=str(row["abstract"]),
            skip_delete=True,
        )
        counts["papers"] += 1

    return counts
