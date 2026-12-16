"""Tests for the read-only knowledge side panel API (`/api/knowledge`)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.kb.format import strip_frontmatter
from rehab_agent.web.app import create_web_app

_VIDEO_URL = "https://www.youtube.com/watch?v=e3Vid000001"
_PAPER_URL = "https://pubmed.ncbi.nlm.nih.gov/32456789/"


def _seed(db: RehabDatabase, kb: TopicKnowledgeBase) -> None:
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.0001",
            "title": "Rotator Cuff Tendinopathy Clinical Practice Guideline",
            "authors": "Doe J",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive rotator cuff loading improves shoulder function.",
            "url": _PAPER_URL,
        }
    )
    db.cache_video(
        {
            "video_id": "e3Vid000001",
            "title": "Shoulder Rotator Cuff Rehab Guide",
            "channel_id": "UC_E3",
            "channel_title": "E3 Rehab",
            "published_at": "2025-02-14",
            "duration_seconds": 980,
            "description": "Rotator cuff loading exercises.",
            "chapters": [],
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "url": _VIDEO_URL,
            "is_trusted_channel": True,
        }
    )
    kb.save_topic(
        topic="Rotator Cuff Tendinopathy",
        slug="rotator-cuff",
        body_md="## Loading\nProgressive rotator cuff\nloading reduces pain [PMID:32456789].",
        cited_sources=["PMID:32456789", "YT:e3Vid000001"],
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Strengthens the posterior rotator cuff.",
        cues=["Pin elbow with rolled towel"],
        demo_videos=[f"{_VIDEO_URL}&t=345s"],
        cited_sources=["PMID:32456789"],
    )


@pytest.fixture
def client(tmp_path: Path, make_web_settings: Callable[..., Settings]) -> TestClient:
    settings = make_web_settings(tmp_path, api_key="")
    db = RehabDatabase(settings.db_path)
    _seed(db, TopicKnowledgeBase(db, settings.kb_dir))
    return TestClient(create_web_app(settings=settings, db=db))


def test_lists_topics_and_exercises(client: TestClient) -> None:
    topics = client.get("/api/knowledge/topics").json()["topics"]
    assert [t["slug"] for t in topics] == ["rotator-cuff"]
    assert topics[0]["title"] == "Rotator Cuff Tendinopathy"
    assert topics[0]["evidence_tier"] == "clinical_practice_guideline"
    assert topics[0]["is_stale"] is False

    exercises = client.get("/api/knowledge/exercises").json()["exercises"]
    assert exercises == [
        {
            "slug": "side-lying-external-rotation",
            "title": "Side-Lying External Rotation",
            "body_area": "shoulder",
            "equipment": "",
            "revision": 1,
            "demo_video_count": 1,
            "paper_count": 1,
        }
    ]


def test_topic_detail_strips_frontmatter_and_keeps_sources(client: TestClient) -> None:
    resp = client.get("/api/knowledge/topics/rotator-cuff")
    assert resp.status_code == 200
    body = resp.json()
    markdown = body["markdown"]
    assert markdown.startswith("# Rotator Cuff Tendinopathy")
    assert "evidence_tier:" not in markdown
    assert "## Verified Sources" in markdown
    assert _PAPER_URL in markdown
    assert body["revision"] == 1
    assert resp.headers["cache-control"].startswith("no-store")


def test_exercise_detail_renders_card_markdown(client: TestClient) -> None:
    body = client.get("/api/knowledge/exercises/side-lying-external-rotation").json()
    assert body["title"] == "Side-Lying External Rotation"
    assert "**Execution Cues**" in body["markdown"]
    assert "Pin elbow with rolled towel" in body["markdown"]
    assert body["demo_video_count"] == 1


def test_detail_endpoints_return_404_for_unknown_slugs(client: TestClient) -> None:
    assert client.get("/api/knowledge/topics/does-not-exist").status_code == 404
    assert client.get("/api/knowledge/topics/..%2F..%2Fetc").status_code == 404
    assert client.get("/api/knowledge/exercises/does-not-exist").status_code == 404


def test_search_returns_typed_hits_with_links_for_videos_and_papers(client: TestClient) -> None:
    resp = client.get("/api/knowledge/search", params={"q": "rotator cuff"})
    assert resp.status_code == 200
    hits = {hit["entity_type"]: hit for hit in resp.json()["hits"]}
    assert set(hits) == {"topic", "exercise", "video", "paper"}

    assert hits["topic"]["id"] == "rotator-cuff"
    assert hits["topic"]["url"] is None
    assert hits["topic"]["badges"] == ["fresh", "clinical_practice_guideline"]

    assert hits["exercise"]["id"] == "side-lying-external-rotation"
    assert hits["exercise"]["badges"] == ["shoulder", "1 video"]

    assert hits["video"]["url"] == _VIDEO_URL
    assert hits["video"]["badges"] == ["E3 Rehab", "trusted"]

    assert hits["paper"]["url"] == _PAPER_URL
    assert "2020" in hits["paper"]["badges"]


def test_search_scope_and_validation(client: TestClient) -> None:
    scoped = client.get("/api/knowledge/search", params={"q": "rotator", "scope": "exercises"})
    assert {hit["entity_type"] for hit in scoped.json()["hits"]} == {"exercise"}

    assert client.get("/api/knowledge/search", params={"q": "---"}).status_code == 400
    assert client.get("/api/knowledge/search", params={"q": ""}).status_code == 422
    bad_scope = client.get("/api/knowledge/search", params={"q": "cuff", "scope": "bogus"})
    assert bad_scope.status_code == 422
    too_many = client.get("/api/knowledge/search", params={"q": "cuff", "limit": 500})
    assert too_many.status_code == 422


def test_knowledge_api_enforces_host_validation(client: TestClient) -> None:
    resp = client.get("/api/knowledge/topics", headers={"Host": "evil.example.com"})
    assert resp.status_code in (400, 403)


def test_strip_frontmatter_only_removes_leading_block() -> None:
    doc = "---\nslug: a\n---\n\n# Title\n\n---\n\nBody"
    assert strip_frontmatter(doc) == "# Title\n\n---\n\nBody"
    assert strip_frontmatter("# No frontmatter") == "# No frontmatter"
