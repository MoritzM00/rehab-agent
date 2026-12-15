"""Offline regression tests for security, secret-redaction, and clinical safety hardening."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import VideoChapter, VideoRecord
from rehab_agent.tools.exercises import create_exercise_tools
from rehab_agent.tools.literature import create_literature_tools
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.youtube import create_youtube_tools
from rehab_agent.utils.identifiers import (
    extract_citations_from_text,
    parse_identifier,
    parse_source_identifier,
)


def _make_video(
    video_id: str,
    *,
    title: str = "Rehab Video",
    channel_id: str = "",
    channel_title: str = "",
    duration_seconds: int | None = 120,
    chapters: list[VideoChapter] | None = None,
    transcript: str = "",
    is_trusted_channel: bool = False,
) -> VideoRecord:
    return {
        "video_id": video_id,
        "title": title,
        "channel_id": channel_id,
        "channel_title": channel_title,
        "published_at": "2025-05-01" if channel_id else "",
        "duration_seconds": duration_seconds,
        "description": "",
        "chapters": chapters or [],
        "transcript": transcript,
        "transcript_language": "en" if transcript else "",
        "extracted_citations": [],
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "is_trusted_channel": is_trusted_channel,
    }


def _seed_paper_and_video(db: RehabDatabase) -> None:
    db.upsert_trusted_channel(
        name="E3 Rehab",
        handle="@E3Rehab",
        channel_id="UC_E3_REAL_0001",
        focus="Evidence-based rehab",
    )
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "pmcid": "PMC7654321",
            "title": "Subacromial Pain Guideline",
            "authors": "Diercks R",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive exercise therapy is first-line care.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    db.cache_video(
        _make_video(
            "e3Vid000001",
            title="Shoulder Impingement Guide",
            channel_id="UC_E3_REAL_0001",
            channel_title="E3 Rehab",
            duration_seconds=980,
            chapters=[
                {
                    "time": "5:45",
                    "seconds": 345,
                    "title": "Side-Lying External Rotation",
                    "url": "https://www.youtube.com/watch?v=e3Vid000001&t=345s",
                }
            ],
            is_trusted_channel=True,
        )
    )


def test_youtube_api_key_sent_via_header_and_redacted_on_http_errors(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    secret_yt_key = "AIzaSy-SUPER-SECRET-YT-KEY-99999"
    secret_email = "clinician-private@example.com"
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if "googleapis.com/youtube" in str(request.url):
            assert request.headers.get("X-Goog-Api-Key") == secret_yt_key
            assert "key" not in request.url.params
            return httpx.Response(403, json={"error": {"message": "quotaExceeded"}})
        if "eutils.ncbi.nlm.nih.gov" in str(request.url):
            return httpx.Response(500, text="Internal error")
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    yt_tools = {
        t.tool_name: t
        for t in create_youtube_tools(db, api_key=secret_yt_key, http_client=http_client)
    }
    lit_client = LiteratureClient(
        db,
        ncbi_email=secret_email,
        http_client=http_client,
        min_request_interval=0.0,
        max_retries=0,
    )
    lit_tools = {t.tool_name: t for t in create_literature_tools(db, client=lit_client)}

    search_err = json.loads(yt_tools["search_youtube"](query="shoulder rehab"))
    assert search_err["status"] == "error"
    assert "403" in search_err["error"]
    assert secret_yt_key not in search_err["error"]
    assert "?" not in search_err["error"]

    video_err = json.loads(yt_tools["get_youtube_video"](video_url_or_id="YT:e3Vid000001"))
    assert video_err["status"] == "error"
    assert "403" in video_err["error"]
    assert secret_yt_key not in video_err["error"]

    lit_err = json.loads(lit_tools["fetch_paper_details"](identifier="PMID:32456789"))
    assert lit_err["status"] == "error"
    assert "500" in lit_err["error"]
    assert secret_email not in lit_err["error"]
    assert "?" not in lit_err["error"]

    assert len(seen_requests) >= 3
    http_client.close()


def test_crossref_doi_path_traversal_encoding_and_url_sanitization(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")

    # Path traversal segments in DOIs are rejected at parse time.
    assert parse_identifier("10.1000/../../journals") is None
    assert extract_citations_from_text("See DOI:10.1000/../../journals.") == []

    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        if "esearch.fcgi" in str(request.url):
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "api.crossref.org/works/" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Null-Safe Crossref Study"],
                        "container-title": ["BJSM"],
                        "published-print": None,
                        "published-online": {"date-parts": [[2025, 1, 1]]},
                        "author": [{"family": "Consortium", "given": None}],
                        "type": "journal-article",
                        "URL": "javascript:alert(1)",
                    }
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    lit_client = LiteratureClient(db, http_client=http_client, min_request_interval=0.0)

    fetched = lit_client.fetch_paper("10.1000/abc?rows=99#frag")
    assert fetched is not None
    source, paper = fetched
    assert source == "crossref"
    assert paper["authors"] == "Consortium"
    assert paper["pub_year"] == "2025"
    # Unsafe non-HTTP remote URL is discarded in favor of canonical doi.org URL.
    assert paper["url"] == "https://doi.org/10.1000/abc?rows=99#frag"

    crossref_url = next(u for u in captured_urls if "api.crossref.org/works/" in u)
    assert "10.1000%2Fabc%3Frows%3D99%23frag" in crossref_url
    assert "?" not in crossref_url
    assert "#" not in crossref_url
    http_client.close()


def test_citation_extraction_and_inline_verification_for_kbs_and_plans(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Markdown-formatted DOIs, space-separated PMIDs, YouTube URLs, and PMCIDs extract cleanly.
    sample = (
        "Evidence (`DOI:10.2519/jospt.2020.9123`, **PMID 32456789**, "
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC7654321/, "
        "https://www.youtube.com/watch?v=e3Vid000001&t=345s, "
        "https://youtu.be/e3Vid000001)."
    )
    extracted = extract_citations_from_text(sample, include_youtube=True, include_pmcid=True)
    assert extracted == [
        "DOI:10.2519/jospt.2020.9123",
        "PMID:32456789",
        "PMC7654321",
        "YT:e3Vid000001",
    ]
    assert parse_source_identifier("YT:e3Vid000001@345s") == ("youtube", "e3Vid000001")
    assert parse_source_identifier("PMC7654321") == ("pmcid", "PMC7654321")

    # KB save accepts backtick-wrapped cached DOI and cached YouTube URL + timestamped YT ref.
    saved_kb = kb.save_topic(
        topic="Subacromial Pain",
        body_md=(
            "Graded loading helps (`DOI:10.2519/jospt.2020.9123`). "
            "Demo: https://www.youtube.com/watch?v=e3Vid000001&t=345s"
        ),
        cited_sources=["YT:e3Vid000001@345s"],
    )
    assert len(saved_kb["verified_sources"]) == 1
    assert len(saved_kb["verified_videos"]) == 1

    # KB save rejects uncached YouTube URL, space-separated PMID, and uncached PMCID inline.
    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Fake Video KB",
            body_md="Watch https://youtu.be/FAKE1234567 for exercises.",
            cited_sources=["PMID:32456789"],
        )

    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Fake PMID KB",
            body_md="Supported by PMID 99999999.",
            cited_sources=["PMID:32456789"],
        )

    with pytest.raises(ValueError, match="Unverified inline citations"):
        kb.save_topic(
            topic="Fake PMC KB",
            body_md="Full text at https://pmc.ncbi.nlm.nih.gov/articles/PMC9999999/.",
            cited_sources=["PMID:32456789"],
        )

    # Rehab plan strict verification checks inline citations in both pillars.
    cond = db.upsert_condition(diagnosis="Subacromial pain", body_area="shoulder")
    mem_tools = {t.tool_name: t for t in create_memory_tools(db)}

    rejected_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="Phase 1",
            understanding_md="Based on PMID 99999999.",
            action_plan_md="Watch https://www.youtube.com/watch?v=FAKE1234567&t=30s.",
            cited_sources=[],
        )
    )
    assert rejected_plan["status"] == "error"
    assert "Unverified inline citations" in rejected_plan["error"]
    assert "PMID:99999999" in rejected_plan["error"]
    assert "YT:FAKE1234567" in rejected_plan["error"]

    # Verified inline citations in plan markdown are merged into verified_sources / verified_videos.
    accepted_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="Phase 1",
            understanding_md="Backed by PMID 32456789 (`DOI:10.2519/jospt.2020.9123`).",
            action_plan_md="Demo: https://www.youtube.com/watch?v=e3Vid000001&t=345s",
            cited_sources=[],
        )
    )
    assert accepted_plan["status"] == "saved"
    assert len(accepted_plan["plan"]["verified_sources"]) == 1
    assert len(accepted_plan["plan"]["verified_videos"]) == 1

    # Blank plan fields are rejected.
    blank_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="   ",
            understanding_md="Valid",
            action_plan_md="Valid",
        )
    )
    assert blank_plan["status"] == "error"


def test_condition_and_exercise_card_partial_updates_preserve_existing_fields(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    mem_tools = {t.tool_name: t for t in create_memory_tools(db)}
    ex_tools = {t.tool_name: t for t in create_exercise_tools(db)}

    created = json.loads(
        mem_tools["save_condition"](
            diagnosis="Supraspinatus tendinopathy",
            body_area="shoulder",
            side="right",
            onset_notes="6 weeks overhead volleyball",
            doctor_precautions="Avoid painful overhead press above 90 degrees",
            equipment="resistance bands, dumbbells",
        )
    )
    assert created["status"] == "saved"
    cid = created["condition"]["id"]

    # Partial update changing only status must NOT wipe doctor_precautions, side, onset, or equipment.
    updated = json.loads(
        mem_tools["save_condition"](
            condition_id=cid,
            diagnosis="Supraspinatus tendinopathy",
            body_area="shoulder",
            status="monitoring",
        )
    )
    assert updated["status"] == "saved"
    cond = updated["condition"]
    assert cond["status"] == "monitoring"
    assert cond["side"] == "right"
    assert cond["doctor_precautions"] == "Avoid painful overhead press above 90 degrees"
    assert cond["onset_notes"] == "6 weeks overhead volleyball"
    assert cond["equipment"] == "resistance bands, dumbbells"

    # Invalid side, status, or empty diagnosis are rejected.
    bad_status = json.loads(
        mem_tools["save_condition"](
            condition_id=cid,
            diagnosis="Supraspinatus tendinopathy",
            body_area="shoulder",
            status="resovled",
        )
    )
    assert bad_status["status"] == "error"
    assert "Invalid status" in bad_status["error"]

    bad_side = json.loads(
        mem_tools["save_condition"](
            diagnosis="Knee pain",
            body_area="knee",
            side="middle",
        )
    )
    assert bad_side["status"] == "error"
    assert "Invalid side" in bad_side["error"]

    empty_diag = json.loads(mem_tools["save_condition"](diagnosis="   ", body_area="knee"))
    assert empty_diag["status"] == "error"

    # Exercise Card partial update preserves precautions, aliases, demo_videos, and cited_sources.
    card = json.loads(
        ex_tools["save_exercise_card"](
            name="Side-Lying External Rotation",
            body_area="shoulder",
            aliases=["sidelying ER"],
            precautions="Keep pain <= 3/10 and avoid shrugging.",
            why_it_helps="Loads posterior rotator cuff.",
            cues=["Tuck elbow"],
            demo_videos=["https://www.youtube.com/watch?v=e3Vid000001&t=345s"],
            cited_sources=["PMID:32456789"],
        )
    )
    assert card["status"] == "saved"

    card_updated = json.loads(
        ex_tools["save_exercise_card"](
            slug="side-lying-external-rotation",
            name="Side-Lying External Rotation",
            body_area="shoulder",
            why_it_helps="Loads infraspinatus and teres minor.",
            cues=["Tuck elbow", "Slow 3s lowering"],
        )
    )
    assert card_updated["status"] == "saved"
    ex = card_updated["exercise"]
    assert ex["revision"] == 2
    assert ex["aliases"] == ["sidelying ER"]
    assert ex["precautions"] == "Keep pain <= 3/10 and avoid shrugging."
    assert ex["demo_video_count"] == 1
    assert ex["paper_count"] == 1

    # Explicitly passing empty list clears demo_videos.
    card_cleared = json.loads(
        ex_tools["save_exercise_card"](
            slug="side-lying-external-rotation",
            name="Side-Lying External Rotation",
            body_area="shoulder",
            why_it_helps="Loads infraspinatus and teres minor.",
            cues=["Tuck elbow"],
            demo_videos=[],
        )
    )
    assert card_cleared["exercise"]["demo_video_count"] == 0
    assert card_cleared["exercise"]["paper_count"] == 1


def test_trusted_channel_spoofing_and_cache_video_trust_flags(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    kb = TopicKnowledgeBase(db, tmp_path / "kb")

    # Imposter channel sharing the display name "E3 Rehab" but different channel_id is NOT trusted.
    spoofed = db.cache_video(
        _make_video(
            "spoofVid001",
            title="Fake E3 Rehab Video",
            channel_id="UC_IMPOSTER_9999",
            channel_title="E3 Rehab",
            is_trusted_channel=True,
        )
    )
    assert spoofed["is_trusted_channel"] is False

    with pytest.raises(ValueError, match="untrusted YouTube videos"):
        kb.save_topic(
            topic="Spoofed Video Topic",
            body_md="Claim [YT:spoofVid001].",
            cited_sources=["YT:spoofVid001"],
        )

    # Partial update on a genuinely trusted video with empty channel metadata preserves trust.
    partial = db.cache_video(
        _make_video(
            "e3Vid000001",
            title="Shoulder Impingement Guide",
            duration_seconds=None,
            transcript="[0:00] Updated transcript.",
            is_trusted_channel=False,
        )
    )
    assert partial["is_trusted_channel"] is True

    # Removing the trusted channel revokes trust, and re-caching a stale dict cannot re-trust it.
    assert db.remove_trusted_channel("E3 Rehab") is True
    after_remove = db.get_cached_video("e3Vid000001")
    assert after_remove is not None
    assert after_remove["is_trusted_channel"] is False

    stale_recache = db.cache_video({**partial, "is_trusted_channel": True})
    assert stale_recache["is_trusted_channel"] is False


def test_clinical_safety_precautions_float_pain_exercise_inline_citations_and_plan_warnings(
    tmp_path: Path,
) -> None:
    from typing import Any, cast

    from rehab_agent.prompts import SYSTEM_PROMPT
    from rehab_agent.tools.responses import format_http_error, redact_secrets

    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    mem_tools = {t.tool_name: t for t in create_memory_tools(db)}
    ex_tools = {t.tool_name: t for t in create_exercise_tools(db)}

    # 1. SYSTEM_PROMPT explicitly includes prompt-injection boundary for untrusted external data.
    assert "prompt-injection boundary" in SYSTEM_PROMPT.lower()
    assert "untrusted" in SYSTEM_PROMPT.lower()

    # 2. Passing empty/whitespace doctor_precautions, side, or status on update preserves existing values.
    created = json.loads(
        mem_tools["save_condition"](
            diagnosis="Supraspinatus tendinopathy",
            body_area="shoulder",
            side="left",
            status="monitoring",
            doctor_precautions="No overhead lifting above 90 degrees",
        )
    )
    cid = created["condition"]["id"]
    updated = json.loads(
        mem_tools["save_condition"](
            condition_id=cid,
            diagnosis="Supraspinatus tendinopathy",
            body_area="shoulder",
            side="   ",
            status="",
            doctor_precautions="   ",
        )
    )
    assert updated["status"] == "saved"
    assert updated["condition"]["doctor_precautions"] == "No overhead lifting above 90 degrees"
    assert updated["condition"]["side"] == "left"
    assert updated["condition"]["status"] == "monitoring"

    # 3. add_checkin rejects float and bool pain scores.
    with pytest.raises(ValueError, match="integer between 0 and 10"):
        db.add_checkin(condition_id=cid, pain_during=cast(Any, 3.5))
    with pytest.raises(ValueError, match="integer between 0 and 10"):
        db.add_checkin(condition_id=cid, pain_24h=cast(Any, True))

    # 4. Exercise Card rejects unverified inline citations across all prose/list fields.
    bad_card = json.loads(
        ex_tools["save_exercise_card"](
            name="Band External Rotation",
            body_area="shoulder",
            why_it_helps="Loads cuff [PMID:99999999].",
            cues=["Keep elbow tucked"],
            precautions="See https://youtu.be/FAKE1234567 for form.",
        )
    )
    assert bad_card["status"] == "error"
    assert "Unverified inline citations" in bad_card["error"]
    assert "PMID:99999999" in bad_card["error"]
    assert "YT:FAKE1234567" in bad_card["error"]

    # Verified inline citation in exercise card succeeds.
    good_card = json.loads(
        ex_tools["save_exercise_card"](
            name="Band External Rotation",
            body_area="shoulder",
            why_it_helps="Supported by [PMID:32456789].",
            cues=["Keep elbow tucked"],
            progressions=["Advance per https://www.youtube.com/watch?v=e3Vid000001&t=345s"],
        )
    )
    assert good_card["status"] == "saved"

    # 5. Exercise Card rejects unverified non-zero timestamp on oEmbed-only video (duration=None),
    #    but allows verified chapter timestamps or t=0.
    db.cache_video(
        _make_video(
            "oembedVid01",
            title="OEmbed Only Demo",
            duration_seconds=None,
            chapters=[
                {
                    "time": "1:00",
                    "seconds": 60,
                    "title": "Demo",
                    "url": "https://www.youtube.com/watch?v=oembedVid01&t=60s",
                }
            ],
        )
    )
    bad_ts = json.loads(
        ex_tools["save_exercise_card"](
            name="Wall Slide",
            body_area="shoulder",
            why_it_helps="Scapular upward rotation.",
            cues=["Keep ribs stacked"],
            demo_videos=["https://www.youtube.com/watch?v=oembedVid01&t=999s"],
        )
    )
    assert bad_ts["status"] == "error"
    assert "unknown" in bad_ts["error"].lower()

    good_ch_ts = json.loads(
        ex_tools["save_exercise_card"](
            name="Wall Slide",
            body_area="shoulder",
            why_it_helps="Scapular upward rotation.",
            cues=["Keep ribs stacked"],
            demo_videos=["https://www.youtube.com/watch?v=oembedVid01&t=60s"],
        )
    )
    assert good_ch_ts["status"] == "saved"

    # 6. save_rehab_plan emits evidence_warning when only untrusted broad-search video is attached.
    db.cache_video(
        _make_video(
            "broadVid999",
            title="Random Gym Video",
            channel_id="UC_RANDOM_9999",
            channel_title="Random Fitness",
            is_trusted_channel=False,
        )
    )
    untrusted_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cid,
            title="Untrusted Video Only Plan",
            understanding_md="Load progressively.",
            action_plan_md="Watch https://www.youtube.com/watch?v=broadVid999",
            cited_sources=["YT:broadVid999"],
        )
    )
    assert untrusted_plan["status"] == "saved"
    assert "evidence_warning" in untrusted_plan
    assert "non-trusted-channel" in untrusted_plan["evidence_warning"]

    trusted_plan = json.loads(
        mem_tools["save_rehab_plan"](
            condition_id=cid,
            title="Trusted Video Plan",
            understanding_md="Load progressively.",
            action_plan_md="Watch https://www.youtube.com/watch?v=e3Vid000001",
            cited_sources=["YT:e3Vid000001"],
        )
    )
    assert trusted_plan["status"] == "saved"
    assert "evidence_warning" not in trusted_plan

    # 7. format_http_error strips userinfo/query/fragment & handles missing request on HTTPStatusError.
    req_with_creds = httpx.Request(
        "GET", "https://user:secretpass@api.example.com/v1/test?api_key=TOPSECRET#frag"
    )
    resp_err = httpx.HTTPStatusError(
        "boom",
        request=req_with_creds,
        response=httpx.Response(403, request=req_with_creds),
    )
    formatted = format_http_error(resp_err)
    assert formatted == "403 Forbidden for https://api.example.com/v1/test"
    assert "secretpass" not in formatted
    assert "TOPSECRET" not in formatted

    detached_resp = httpx.Response(502)
    detached_err = httpx.HTTPStatusError("boom", request=cast(Any, None), response=detached_resp)
    assert format_http_error(detached_err) == "502 Bad Gateway"

    redacted = redact_secrets(
        "Failed GET https://me:pw@host.test/path?key=AIza123&email=doc@clinic.org with AIza123",
        secrets=("AIza123", "doc@clinic.org"),
    )
    assert "AIza123" not in redacted
    assert "doc@clinic.org" not in redacted
    assert "pw" not in redacted
    assert "https://host.test/path" in redacted
