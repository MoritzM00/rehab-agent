"""Unified SQLite FTS5 BM25 query execution and hit enrichment."""

from __future__ import annotations

import re
import sqlite3
from typing import cast

from rehab_agent.storage.fts_index import parse_chapters, parse_str_list
from rehab_agent.storage.models import KnowledgeSearchHit, SearchEntityType
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    format_canonical_citation,
    format_youtube_citation,
)

_FTS_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_MAX_FTS_TOKENS = 16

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


def build_fts_queries(raw_query: str) -> tuple[list[str], str, str]:
    """Tokenize a search query into Unicode-aware AND / OR FTS5 match expressions."""
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _FTS_TOKEN_RE.findall(raw_query.lower()):
        if match not in seen:
            seen.add(match)
            tokens.append(match)
            if len(tokens) >= _MAX_FTS_TOKENS:
                break
    if not tokens:
        return [], "", ""
    terms = [f'"{tok}"*' if len(tok) >= 2 else f'"{tok}"' for tok in tokens]
    and_query = " ".join(terms)
    or_query = " OR ".join(terms) if len(terms) > 1 else ""
    return tokens, and_query, or_query


def _enrich_search_hit_in_conn(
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
        row = conn.execute(
            """
            SELECT slug, body_area, equipment, aliases_json,
                   (SELECT COUNT(*) FROM exercise_papers WHERE exercise_slug = ec.slug) AS paper_count
            FROM exercise_cards ec
            WHERE ec.slug = ?
            """,
            (entity_id,),
        ).fetchone()
        if row is None:
            return {}
        vid_rows = conn.execute(
            """
            SELECT ev.video_id, ev.start_seconds, ev.chapter_title,
                   vc.title, vc.is_trusted_channel
            FROM exercise_videos ev
            JOIN video_cache vc ON vc.video_id = ev.video_id
            WHERE ev.exercise_slug = ?
            ORDER BY vc.is_trusted_channel DESC, ev.created_at ASC, ev.video_id ASC
            """,
            (entity_id,),
        ).fetchall()
        return {
            "slug": str(row["slug"]),
            "body_area": str(row["body_area"]),
            "equipment": str(row["equipment"]),
            "aliases": parse_str_list(row["aliases_json"]),
            "demo_videos": [
                {
                    "citation": format_youtube_citation(str(v["video_id"])),
                    "title": str(v["title"]),
                    "chapter_title": str(v["chapter_title"]),
                    "url": canonical_youtube_url(
                        str(v["video_id"]),
                        start_seconds=int(v["start_seconds"]) or None,
                    ),
                    "is_trusted_channel": bool(v["is_trusted_channel"]),
                }
                for v in vid_rows
            ],
            "paper_count": int(row["paper_count"]),
        }

    if entity_type == "video":
        row = conn.execute(
            """
            SELECT video_id, channel_title, is_trusted_channel, url, chapters_json
            FROM video_cache
            WHERE video_id = ?
            LIMIT 1
            """,
            (entity_id,),
        ).fetchone()
        if row is None:
            return {}
        chapters = parse_chapters(row["chapters_json"])
        matching_chapters = [
            {"time": ch["time"], "title": ch["title"], "url": ch["url"]}
            for ch in chapters
            if any(tok in ch["title"].lower() for tok in tokens)
        ][:3]
        vid = str(row["video_id"])
        return {
            "video_id": vid,
            "citation": format_youtube_citation(vid),
            "channel_title": str(row["channel_title"]),
            "is_trusted_channel": bool(row["is_trusted_channel"]),
            "url": str(row["url"]),
            "chapters_count": len(chapters),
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


def search_knowledge_in_conn(
    conn: sqlite3.Connection,
    query: str,
    *,
    scope: str = "all",
    limit: int = 8,
) -> list[KnowledgeSearchHit]:
    """Run BM25 full-text search across local KBs, Exercise Cards, cached videos, and papers."""
    scope_key = scope.strip().lower() or "all"
    if scope_key not in _SEARCH_SCOPE_MAP:
        valid = ", ".join(("all", "topics", "exercises", "videos", "papers"))
        raise ValueError(f"Unsupported search scope '{scope}'. Choose one of: {valid}.")
    entity_types = _SEARCH_SCOPE_MAP[scope_key]

    tokens, and_query, or_query = build_fts_queries(query)
    if not and_query:
        raise ValueError("Search query must contain at least one alphanumeric term.")

    clamped_limit = max(1, min(int(limit), 25))
    fetch_limit = min(clamped_limit * 2, 50)

    def _run_fts(fts_expr: str) -> list[sqlite3.Row]:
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
                (fts_expr, fetch_limit),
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
            (fts_expr, *entity_types, fetch_limit),
        ).fetchall()

    def _build_hit(row: sqlite3.Row) -> KnowledgeSearchHit | None:
        etype = cast(SearchEntityType, str(row["entity_type"]))
        eid = str(row["entity_id"])
        metadata = _enrich_search_hit_in_conn(
            conn,
            entity_type=etype,
            entity_id=eid,
            tokens=tokens,
        )
        if not metadata:
            return None
        snippet_text = (
            str(row["body_snippet"] or "").strip() or str(row["alias_snippet"] or "").strip()
        )
        return {
            "entity_type": etype,
            "entity_id": eid,
            "title": str(row["title"]),
            "snippet": " ".join(snippet_text.split()),
            "score": round(float(row["rank"]), 4),
            "metadata": metadata,
        }

    and_hits: list[KnowledgeSearchHit] = []
    seen_keys: set[tuple[str, str]] = set()
    for row in _run_fts(and_query):
        key = (str(row["entity_type"]), str(row["entity_id"]))
        if key in seen_keys:
            continue
        hit = _build_hit(row)
        if hit is not None:
            seen_keys.add(key)
            and_hits.append(hit)
            if len(and_hits) >= clamped_limit:
                return and_hits

    if not or_query:
        return and_hits

    remaining = clamped_limit - len(and_hits)
    or_hits: list[KnowledgeSearchHit] = []
    for row in _run_fts(or_query):
        key = (str(row["entity_type"]), str(row["entity_id"]))
        if key in seen_keys:
            continue
        hit = _build_hit(row)
        if hit is not None:
            seen_keys.add(key)
            or_hits.append(hit)
            if len(or_hits) >= remaining:
                break

    if and_hits and or_hits:
        worst_and_score = max(h["score"] for h in and_hits)
        best_or_score = min(h["score"] for h in or_hits)
        if best_or_score <= worst_and_score:
            shift = (worst_and_score - best_or_score) + 1.0
            for hit in or_hits:
                hit["score"] = round(hit["score"] + shift, 4)

    return and_hits + or_hits
