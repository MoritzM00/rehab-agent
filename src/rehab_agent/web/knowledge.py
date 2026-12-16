"""Read-only JSON endpoints backing the web UI knowledge side panel.

Browses and searches the local Topic KBs, Exercise Cards, cached videos, and cached papers
without invoking the model or writing to storage.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Literal, TypedDict

from fastapi import APIRouter, HTTPException, Query

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.kb.format import strip_frontmatter
from rehab_agent.storage.models import (
    EvidenceTier,
    KBTopicSummary,
    KnowledgeSearchHit,
    SearchEntityType,
)
from rehab_agent.web.render import render_exercise_card_md

logger = logging.getLogger(__name__)

KnowledgeScope = Literal["all", "topics", "exercises", "videos", "papers"]

_MAX_QUERY_CHARS = 200
_STORAGE_ERROR_DETAIL = "Failed to read local knowledge storage. Check server logs for details."


class TopicFreshness(TypedDict):
    evidence_tier: EvidenceTier
    revision: int
    source_count: int
    last_verified_at: str
    age_days: int | None
    is_stale: bool
    is_low_evidence: bool
    freshness_warning: str | None


class TopicListView(TopicFreshness):
    slug: str
    title: str


class TopicDetailView(TopicListView):
    markdown: str


class ExerciseListView(TypedDict):
    slug: str
    title: str
    body_area: str
    equipment: str
    revision: int
    demo_video_count: int
    paper_count: int


class ExerciseDetailView(ExerciseListView):
    markdown: str


class KnowledgeHitView(TypedDict):
    entity_type: SearchEntityType
    id: str
    title: str
    snippet: str
    badges: list[str]
    url: str | None


def _topic_freshness(item: KBTopicSummary) -> TopicFreshness:
    return {
        "evidence_tier": item["evidence_tier"],
        "revision": item["revision"],
        "source_count": item["source_count"],
        "last_verified_at": item["last_verified_at"],
        "age_days": item["age_days"],
        "is_stale": item["is_stale"],
        "is_low_evidence": item["is_low_evidence"],
        "freshness_warning": item["freshness_warning"],
    }


def _str_meta(metadata: dict[str, object], key: str) -> str:
    value = metadata.get(key)
    return str(value).strip() if value is not None else ""


def _hit_badges(hit: KnowledgeSearchHit) -> list[str]:
    meta = hit["metadata"]
    etype = hit["entity_type"]
    badges: list[str] = []
    if etype == "topic":
        badges.append("stale" if meta.get("is_stale") else "fresh")
        badges.append(_str_meta(meta, "evidence_tier"))
    elif etype == "exercise":
        badges.append(_str_meta(meta, "body_area"))
        videos = meta.get("demo_videos")
        if isinstance(videos, list) and videos:
            badges.append(f"{len(videos)} video{'s' if len(videos) != 1 else ''}")
    elif etype == "video":
        badges.append(_str_meta(meta, "channel_title"))
        if meta.get("is_trusted_channel"):
            badges.append("trusted")
    elif etype == "paper":
        badges.append(_str_meta(meta, "citation"))
        badges.append(_str_meta(meta, "pub_year"))
    return [badge for badge in badges if badge]


def _hit_view(hit: KnowledgeSearchHit) -> KnowledgeHitView:
    meta = hit["metadata"]
    etype = hit["entity_type"]
    if etype in ("topic", "exercise"):
        identifier = _str_meta(meta, "slug") or hit["entity_id"]
        url: str | None = None
    else:
        identifier = hit["entity_id"]
        url = _str_meta(meta, "url") or None
    return {
        "entity_type": etype,
        "id": identifier,
        "title": hit["title"],
        "snippet": hit["snippet"],
        "badges": _hit_badges(hit),
        "url": url,
    }


def create_knowledge_router(*, settings: Settings, db: RehabDatabase) -> APIRouter:
    """Create the read-only `/api/knowledge` router for the knowledge side panel."""
    router = APIRouter(prefix="/api/knowledge")

    def _kb() -> TopicKnowledgeBase:
        return TopicKnowledgeBase(db, settings.kb_dir)

    def _list_topics() -> list[TopicListView]:
        return [
            {"slug": item["slug"], "title": item["topic"], **_topic_freshness(item)}
            for item in _kb().list_topics()
            if item["file_exists"]
        ]

    def _read_topic(slug: str) -> TopicDetailView | None:
        entry = _kb().read_topic(slug)
        if entry is None:
            return None
        return {
            "slug": entry["slug"],
            "title": entry["topic"],
            **_topic_freshness(entry),
            "markdown": strip_frontmatter(entry["content_md"]),
        }

    def _list_exercises() -> list[ExerciseListView]:
        return [
            {
                "slug": card["slug"],
                "title": card["name"],
                "body_area": card["body_area"],
                "equipment": card["equipment"],
                "revision": card["revision"],
                "demo_video_count": card["demo_video_count"],
                "paper_count": card["paper_count"],
            }
            for card in db.list_exercise_cards()
        ]

    def _read_exercise(slug: str) -> ExerciseDetailView | None:
        card = db.get_exercise_card(slug)
        if card is None:
            return None
        return {
            "slug": card["slug"],
            "title": card["name"],
            "body_area": card["body_area"],
            "equipment": card["equipment"],
            "revision": card["revision"],
            "demo_video_count": len(card["demo_videos"]),
            "paper_count": len(card["verified_sources"]),
            "markdown": render_exercise_card_md(card),
        }

    def _search(query: str, scope: KnowledgeScope, limit: int) -> list[KnowledgeHitView]:
        return [_hit_view(hit) for hit in _kb().search(query, scope=scope, limit=limit)]

    @router.get("/topics")
    async def list_topics() -> dict[str, list[TopicListView]]:
        try:
            return {"topics": await asyncio.to_thread(_list_topics)}
        except (OSError, sqlite3.Error) as exc:
            logger.exception("Failed to list Topic KBs")
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc

    @router.get("/topics/{slug}")
    async def get_topic(slug: str) -> TopicDetailView:
        try:
            topic = await asyncio.to_thread(_read_topic, slug)
        except (OSError, UnicodeDecodeError, sqlite3.Error) as exc:
            logger.exception("Failed to read Topic KB %r", slug)
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc
        if topic is None:
            raise HTTPException(status_code=404, detail=f"Topic KB '{slug}' not found.")
        return topic

    @router.get("/exercises")
    async def list_exercises() -> dict[str, list[ExerciseListView]]:
        try:
            return {"exercises": await asyncio.to_thread(_list_exercises)}
        except sqlite3.Error as exc:
            logger.exception("Failed to list Exercise Cards")
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc

    @router.get("/exercises/{slug}")
    async def get_exercise(slug: str) -> ExerciseDetailView:
        try:
            card = await asyncio.to_thread(_read_exercise, slug)
        except sqlite3.Error as exc:
            logger.exception("Failed to read Exercise Card %r", slug)
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc
        if card is None:
            raise HTTPException(status_code=404, detail=f"Exercise Card '{slug}' not found.")
        return card

    @router.get("/search")
    async def search(
        q: str = Query(..., min_length=1, max_length=_MAX_QUERY_CHARS),
        scope: KnowledgeScope = "all",
        limit: int = Query(default=20, ge=1, le=25),
    ) -> dict[str, object]:
        try:
            hits = await asyncio.to_thread(_search, q, scope, limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            logger.exception("Local knowledge search failed")
            raise HTTPException(status_code=500, detail=_STORAGE_ERROR_DETAIL) from exc
        return {"query": q, "scope": scope, "hits": hits}

    return router
