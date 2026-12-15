"""Offline hardening tests for YouTube client, web knowledge renderers, and KB error handling."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from rehab_agent.clients.youtube import (
    MAX_TRUSTED_CHANNELS_PER_SEARCH,
    YouTubeClient,
    parse_chapters_from_description,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KnowledgeSearchHit
from rehab_agent.tools.kb import create_kb_tools
from rehab_agent.tools.youtube import create_youtube_tools
from rehab_agent.web.render_knowledge import (
    render_context_md,
    render_exercise_card_md,
    render_search_results_md,
)


def test_youtube_chapters_duration_filter_bullets_ranges_and_channel_cap(tmp_path: Path) -> None:
    desc = (
        "- 0:00 - 1:30 Warmup\n"
        "• 1:30 Side-Lying ER\n"
        "1. 3:00 Scapular Slides\n"
        "99:00 Out Of Bounds Chapter\n"
    )
    chapters = parse_chapters_from_description(desc, "vid12345678", duration_seconds=600)
    assert [c["title"] for c in chapters] == ["Warmup", "Side-Lying ER", "Scapular Slides"]
    assert [c["seconds"] for c in chapters] == [0, 90, 180]

    # preferred_channels is capped to MAX_TRUSTED_CHANNELS_PER_SEARCH.
    db = RehabDatabase(tmp_path / "rehab.db")
    searched_channels: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/search" in url:
            cid = request.url.params.get("channelId")
            if cid:
                searched_channels.append(cid)
            return httpx.Response(200, json={"items": None})
        return httpx.Response(200, json={"items": []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt_client = YouTubeClient(db, api_key="test-key", http_client=http_client)
    tools = {t.tool_name: t for t in create_youtube_tools(db, client=yt_client)}
    channel_ids = [f"UC{i:022d}" for i in range(8)]
    res = json.loads(
        tools["search_youtube"](
            query="rotator cuff",
            preferred_channels=channel_ids,
            trusted_only=True,
        )
    )
    assert res["status"] == "ok"
    assert len(searched_channels) == MAX_TRUSTED_CHANNELS_PER_SEARCH
    http_client.close()


def test_youtube_oembed_fallback_on_api_403_and_null_safe_json(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/videos" in url:
            return httpx.Response(403, json={"error": {"message": "quotaExceeded"}})
        if "youtube.com/oembed" in url:
            return httpx.Response(
                200,
                json={
                    "title": "E3 Rehab Tendon Guide",
                    "author_name": "E3 Rehab",
                    "author_url": "https://www.youtube.com/@E3Rehab",
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tools = {
        t.tool_name: t
        for t in create_youtube_tools(
            db,
            api_key="test-key",
            http_client=http_client,
            transcript_fetcher=lambda _v, _l: ("[0:00] Transcript ok.", "en"),
        )
    }
    res = json.loads(tools["get_youtube_video"](video_url_or_id="YT:e3Vid000009"))
    assert res["status"] == "ok"
    assert res["source"] == "oembed"
    assert "HTTP 403" in res["metadata_note"]
    assert res["video"]["title"] == "E3 Rehab Tendon Guide"
    assert res["video"]["is_trusted_channel"] is True
    http_client.close()


def test_web_search_rendering_parity_and_markdown_escaping(tmp_path: Path) -> None:
    hits: list[KnowledgeSearchHit] = [
        {
            "entity_type": "topic",
            "entity_id": "rotator-cuff",
            "title": "Rotator Cuff Tendinopathy",
            "snippet": "Graded loading",
            "score": -1.0,
            "metadata": {
                "slug": "rotator-cuff",
                "is_stale": False,
                "evidence_tier": "clinical_practice_guideline",
            },
        },
        {
            "entity_type": "exercise",
            "entity_id": "side-lying-er",
            "title": "Side-Lying ER",
            "snippet": "Posterior cuff",
            "score": -0.9,
            "metadata": {
                "slug": "side-lying-er",
                "body_area": "shoulder",
                "demo_videos": [{"video_id": "abc12345678"}],
            },
        },
        {
            "entity_type": "video",
            "entity_id": "abc12345678",
            "title": "Shoulder Guide",
            "snippet": "Exercise demo",
            "score": -0.8,
            "metadata": {
                "citation": "YT:abc12345678",
                "channel_title": "E3 Rehab",
                "is_trusted_channel": True,
                "matching_chapters": [{"time": "5:45", "title": "External Rotation"}],
            },
        },
        {
            "entity_type": "paper",
            "entity_id": "pmid:32456789",
            "title": "JOSPT CPG",
            "snippet": "First-line care",
            "score": -0.7,
            "metadata": {"citation": "PMID:32456789", "pub_year": "2020"},
        },
    ]
    md = render_search_results_md("shoulder", hits)
    assert "clinical_practice_guideline" in md
    assert "shoulder · 1 video(s)" in md
    assert "E3 Rehab · Trusted" in md
    assert "ch 5:45 External Rotation" in md
    assert "[PMID:32456789 2020]" in md

    # Escapes [ and ] in link titles and collapses multi-line context notes.
    card_md = render_exercise_card_md(
        {
            "slug": "test-ex",
            "name": "Test Exercise",
            "aliases": [],
            "body_area": "shoulder",
            "target_tissues": "cuff",
            "movement_pattern": "",
            "equipment": "band",
            "why_it_helps": "Builds capacity",
            "cues": ["Keep elbow tucked"],
            "regressions": [],
            "progressions": [],
            "precautions": "",
            "revision": 1,
            "demo_video_count": 1,
            "paper_count": 1,
            "created_at": "2026-01-01",
            "updated_at": "2026-01-01",
            "demo_videos": [
                {
                    "video_id": "abc12345678",
                    "citation": "YT:abc12345678",
                    "title": "Shoulder [Part 1]",
                    "channel_title": "E3 Rehab",
                    "is_trusted_channel": True,
                    "start_seconds": 0,
                    "chapter_title": "",
                    "url": "https://www.youtube.com/watch?v=abc12345678",
                }
            ],
            "verified_sources": [
                {
                    "cache_key": "pmid:1",
                    "pmid": "1",
                    "doi": None,
                    "title": "Study [Updated]",
                    "authors": "",
                    "journal": "",
                    "pub_year": "2025",
                    "pub_types": "",
                    "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
                }
            ],
        }
    )
    assert r"[Shoulder \[Part 1\]]" in card_md
    assert r"[Study \[Updated\]]" in card_md

    db = RehabDatabase(tmp_path / "ctx.db")
    db.upsert_condition(
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        onset_notes="Line one\nLine two",
        doctor_precautions="No overhead\nNo behind-neck",
    )
    ctx_md = render_context_md(db)
    assert "- **History:** Line one Line two" in ctx_md
    assert "- **Doctor Precautions:** No overhead No behind-neck" in ctx_md


def test_kb_tools_catch_os_and_unicode_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = RehabDatabase(tmp_path / "kb.db")
    kb = TopicKnowledgeBase(db, tmp_path / "kb")
    tools = {t.tool_name: t for t in create_kb_tools(kb)}

    def raise_os_error() -> list[dict[str, object]]:
        raise OSError("disk read failed")

    def raise_unicode_error(_slug: str) -> dict[str, object] | None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")

    monkeypatch.setattr(kb, "list_topics", raise_os_error)
    monkeypatch.setattr(kb, "read_topic", raise_unicode_error)

    list_res = json.loads(tools["list_topic_kbs"]())
    assert list_res["status"] == "error"
    assert "disk read failed" in list_res["error"]

    read_res = json.loads(tools["read_topic_kb"](slug="shoulder"))
    assert read_res["status"] == "error"
    assert "Failed to read Topic Knowledge Base" in read_res["error"]


def test_youtube_channel_binding_preferred_mode_oembed_upgrade_and_error_isolation(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    db.upsert_trusted_channel(name="NoHandle PT", handle="", focus="Rehab")

    calls = {"search_by_name": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/youtube/v3/channels" in url:
            # Simulate forHandle returning empty for E3 Rehab -> must NOT fuzzy auto-bind!
            return httpx.Response(200, json={"items": []})
        if "/youtube/v3/search" in url and request.url.params.get("type") == "channel":
            calls["search_by_name"] += 1
            q = request.url.params.get("q", "")
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": {"channelId": "UC_WRONG_FUZZY_00000001"},
                            "snippet": {"title": f"{q} Fan Clips"},
                        },
                        {
                            "id": {"channelId": "UC_EXACT_MATCH_00000002"},
                            "snippet": {"title": "NoHandle PT"},
                        },
                    ]
                },
            )
        if "/youtube/v3/search" in url and request.url.params.get("type") == "video":
            cid = request.url.params.get("channelId")
            if cid == "UC0000000000000000000001":
                return httpx.Response(500, text="transient error")
            if cid == "UC0000000000000000000002":
                return httpx.Response(200, json={"items": [{"id": {"videoId": "okVid000001"}}]})
            return httpx.Response(200, json={"items": []})
        if "/youtube/v3/videos" in url:
            vid = request.url.params.get("id")
            if vid == "okVid000001":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "okVid000001",
                                "snippet": {
                                    "title": "Good Demo",
                                    "channelId": "UC0000000000000000000002",
                                    "channelTitle": "Other PT",
                                    "publishedAt": "2025-01-01T00:00:00Z",
                                    "description": "See PMID:32456789.",
                                },
                                "contentDetails": {"duration": "PT2M00S"},
                            }
                        ]
                    },
                )
            if vid == "oembedStub1":
                return httpx.Response(500, text="API error")
            if vid == "oembedStub2":
                return httpx.Response(200, json={"items": []})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt = YouTubeClient(
        db,
        api_key="test-key",
        literature_client=None,
        http_client=http_client,
        transcript_fetcher=lambda _v, _l: ("", "en"),
    )

    # 1. Channel with handle whose forHandle returns empty is NOT fuzzy-searched or auto-persisted.
    e3 = next(c for c in db.list_trusted_channels() if c["name"] == "E3 Rehab")
    assert yt._resolve_trusted_channel_id(http_client, e3) is None
    assert calls["search_by_name"] == 0

    # 2. Channel without handle matches exact title only and does NOT auto-persist channel_id.
    no_handle = next(c for c in db.list_trusted_channels() if c["name"] == "NoHandle PT")
    assert yt._resolve_trusted_channel_id(http_client, no_handle) == "UC_EXACT_MATCH_00000002"
    refreshed = next(c for c in db.list_trusted_channels() if c["name"] == "NoHandle PT")
    assert refreshed["channel_id"] == ""

    # 3. Untrusted preferred_channels do NOT mislabel search_mode='trusted_channels',
    #    and transient failure on channel 1 does NOT abort channel 2.
    res = yt.search_videos(
        "shoulder",
        preferred_channels=["UC0000000000000000000001", "UC0000000000000000000002"],
        trusted_only=True,
    )
    assert res["search_mode"] == "preferred_channels"
    assert res["trusted_channels_searched"] == []
    assert res["channels_searched"] == ["UC0000000000000000000001", "UC0000000000000000000002"]
    assert res["count"] == 1

    # 4. literature_client=None reports extracted citations in skipped_citations instead of dropping.
    vid_payload = yt.get_video("YT:okVid000001", include_transcript=False, verify_citations=True)
    assert vid_payload is not None
    vid_obj = vid_payload["video"]
    assert isinstance(vid_obj, dict)
    assert vid_obj["skipped_citations"] == ["PMID:32456789"]
    assert "not auto-verified" in str(vid_payload.get("citations_note", ""))

    # 5. Cached oEmbed video falls back to cached record when API upgrade fails or returns [].
    for stub_id in ("oembedStub1", "oembedStub2"):
        db.cache_video(
            {
                "video_id": stub_id,
                "title": f"Cached {stub_id}",
                "channel_id": "",
                "channel_title": "Unknown",
                "published_at": "",
                "duration_seconds": None,
                "description": "",
                "chapters": [],
                "transcript": "",
                "transcript_language": "",
                "extracted_citations": [],
                "url": f"https://www.youtube.com/watch?v={stub_id}",
                "is_trusted_channel": False,
            }
        )
    fallback_err = yt.get_video("YT:oembedStub1", include_transcript=False)
    assert fallback_err is not None
    assert fallback_err["source"] == "local_cache"
    assert "HTTP 500" in str(fallback_err.get("metadata_note", ""))

    fallback_empty = yt.get_video("YT:oembedStub2", include_transcript=False)
    assert fallback_empty is not None
    assert fallback_empty["source"] == "local_cache"
    assert "no metadata" in str(fallback_empty.get("metadata_note", ""))
    http_client.close()
