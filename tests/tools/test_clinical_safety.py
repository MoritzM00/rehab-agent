"""Offline regression tests for clinical safety, partial updates, and error redaction."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from rehab_agent.prompts import RESEARCHER_SYSTEM_PROMPT, SYSTEM_PROMPT
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import VideoChapter, VideoRecord
from rehab_agent.tools.exercises import create_exercise_tools
from rehab_agent.tools.extractor import EXTRACTOR_SYSTEM_PROMPT
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.responses import format_http_error, redact_secrets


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


def test_clinical_safety_precautions_float_pain_exercise_inline_citations_and_plan_warnings(
    tmp_path: Path,
) -> None:
    db = RehabDatabase(tmp_path / "rehab.db")
    _seed_paper_and_video(db)
    mem_tools = {t.tool_name: t for t in create_memory_tools(db)}
    ex_tools = {t.tool_name: t for t in create_exercise_tools(db)}

    # 1. Prompts enforce prompt-injection boundary and strict claim-to-source fidelity.
    assert "prompt-injection boundary" in SYSTEM_PROMPT.lower()
    assert "untrusted" in SYSTEM_PROMPT.lower()
    assert "do not immediately call `read_topic_kb`" in SYSTEM_PROMPT.lower()
    assert "scope-only abstracts" in RESEARCHER_SYSTEM_PROMPT.lower()
    assert "claim-to-source fidelity" in RESEARCHER_SYSTEM_PROMPT.lower()
    assert "not reported in source" in EXTRACTOR_SYSTEM_PROMPT.lower()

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
