"""Offline tests for the Exercise Card Curator sub-pipeline (`prepare_exercise_cards`)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.curator import create_curator_tool
from rehab_agent.tools.research.pipeline.llm import StageLLMResponse


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-2.5-pro",
        data_dir=tmp_path / "data",
        youtube_api_key="yt-test-key",
    )


def _seed_paper_and_video(db: RehabDatabase) -> None:
    db.cache_paper(
        {
            "pmid": "39045713",
            "doi": "10.1000/test",
            "title": "Dutch guideline on patellar tendinopathy",
            "authors": "van der Vlist AC",
            "journal": "Br J Sports Med",
            "pub_year": "2025",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive tendon loading.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/39045713/",
        }
    )
    db.cache_video(
        {
            "video_id": "abc12345678",
            "title": "Spanish Squat Isometric Demo",
            "channel_id": "UCe3rehab000000000000001",
            "channel_title": "E3 Rehab",
            "published_at": "2025-01-01T00:00:00Z",
            "description": "How to perform the Spanish squat for patellar tendinopathy.",
            "duration_seconds": 180,
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "transcript": "",
            "transcript_language": "",
            "extracted_citations": [],
            "chapters": [
                {
                    "seconds": 30,
                    "time": "0:30",
                    "title": "Spanish Squat Setup",
                    "url": "https://www.youtube.com/watch?v=abc12345678&t=30s",
                }
            ],
            "is_trusted_channel": True,
        }
    )


def test_prepare_exercise_cards_creates_cards_with_strict_grounding(tmp_path: Path) -> None:
    """Curator creates cards, keeps only verified URLs/PMIDs, and drops hallucinated ones."""
    settings = _make_settings(tmp_path)
    db = RehabDatabase(tmp_path / "rehab.db")
    db.init_db()
    _seed_paper_and_video(db)

    def yt_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": []}, request=request)

    llm_calls: list[str] = []

    def fake_stage_llm(
        *,
        stage: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> StageLLMResponse:
        llm_calls.append(stage)
        assert "Spanish Squat Isometric" in user_prompt
        payload = {
            "cards": [
                {
                    "name": "Spanish Squat Isometric",
                    "slug": "spanish-squat-isometric",
                    "body_area": "knee",
                    "aliases": ["spanish squat"],
                    "target_tissues": "quadriceps, patellar tendon",
                    "movement_pattern": "isometric knee extension",
                    "equipment": "heavy resistance band, sturdy anchor",
                    "why_it_helps": "Loads the patellar tendon with upright shin alignment.",
                    "cues": ["Loop band behind knees.", "Keep shins vertical and sit back."],
                    "regressions": ["Wall sit isometric"],
                    "progressions": ["Hold a dumbbell at chest"],
                    "precautions": "Keep knee discomfort within tolerable range.",
                    "demo_videos": [
                        "https://www.youtube.com/watch?v=abc12345678&t=30s",
                        "https://www.youtube.com/watch?v=HALLUCINATE",
                    ],
                    "cited_sources": ["PMID:39045713", "PMID:99999999"],
                }
            ]
        }
        return StageLLMResponse(text=json.dumps(payload))

    with httpx.Client(transport=httpx.MockTransport(yt_handler)) as http_client:
        yt_client = YouTubeClient(db, api_key="", http_client=http_client)
        [prepare_exercise_cards] = create_curator_tool(
            settings=settings,
            db=db,
            youtube_client=yt_client,
            stage_llm=fake_stage_llm,
        )
        raw = prepare_exercise_cards(
            exercises=[{"name": "Spanish Squat Isometric", "body_area": "knee"}],
            body_area="knee",
            cited_sources=["PMID:39045713", "PMID:99999999"],
            clinical_context="patellar tendinopathy",
            include_videos=True,
        )

    result = json.loads(raw)
    assert result["status"] == "ok"
    assert result["curated_count"] == 1
    assert result["reused_count"] == 0
    assert llm_calls == ["curate_cards"]

    card_receipt = result["cards"][0]
    assert card_receipt["slug"] == "spanish-squat-isometric"
    assert card_receipt["action"] == "created"
    assert [v["url"] for v in card_receipt["demo_videos"]] == [
        "https://www.youtube.com/watch?v=abc12345678&t=30s"
    ]
    assert card_receipt["paper_count"] == 1

    # Calling again for the same already-complete card short-circuits with 0 LLM calls.
    raw_second = prepare_exercise_cards(
        exercises=["Spanish Squat Isometric"],
        body_area="knee",
        include_videos=True,
    )
    second = json.loads(raw_second)
    assert second["status"] == "ok"
    assert second["reused_count"] == 1
    assert second["curated_count"] == 0
    assert len(llm_calls) == 1


def test_curator_limits_each_card_to_its_own_candidates(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "test.db")
    _seed_paper_and_video(db)

    def generate(**kwargs: object) -> str:
        card = {
            "name": "Wrist curl",
            "body_area": "wrist",
            "slug": "spanish-squat-isometric",
            "why_it_helps": "Wrist exercise",
            "cues": ["Controlled movement"],
            "demo_videos": ["https://www.youtube.com/watch?v=abc12345678&t=30s"],
            "cited_sources": ["PMID:39045713"],
        }
        return json.dumps({"cards": [card, {**card, "name": "Unexpected"}]})

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)
    result = json.loads(
        prepare(
            exercises=[
                {
                    "name": "Spanish Squat Isometric",
                    "cited_sources": ["PMID:39045713"],
                    "demo_videos": ["https://www.youtube.com/watch?v=abc12345678&t=30s"],
                },
                {"name": "Wrist curl", "body_area": "wrist"},
            ],
            body_area="general",
            include_videos=False,
        )
    )
    assert result["count"] == 1
    assert result["cards"][0]["slug"] == "wrist-curl"
    assert result["cards"][0]["demo_videos"] == []
    assert result["cards"][0]["paper_count"] == 0
    assert len(result["warnings"]) == 2


def test_reuse_refresh_and_equipment_variants(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "cards.db")
    _seed_paper_and_video(db)
    paper = db.get_cached_paper(pmid="39045713")
    assert paper is not None
    db.cache_paper(
        {**paper, "pmid": "39045714", "doi": "10.1000/other", "cache_key": "pmid:39045714"}
    )
    original = db.upsert_exercise_card(
        name="Exercise",
        aliases=["Alias"],
        body_area="arm",
        equipment="Band, bench",
        cues=["Original"],
        why_it_helps="Original",
        cited_sources=["PMID:39045713"],
        demo_videos=["https://www.youtube.com/watch?v=abc12345678&t=30s"],
    )
    calls: list[str] = []

    def generate(*, user_prompt: str, **kwargs: object) -> str:
        calls.append(user_prompt)
        if len(calls) == 1:
            raise RuntimeError("Unavailable")
        return json.dumps(
            {
                "cards": [
                    {
                        "name": "Exercise",
                        "body_area": "arm",
                        "why_it_helps": "Updated",
                        "cues": ["Updated"],
                        "cited_sources": ["PMID:39045714"],
                    }
                ]
            }
        )

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)

    def run(name: str, equipment: str, citation: str) -> dict:
        return json.loads(
            prepare(
                exercises=[{"name": name, "equipment": equipment, "cited_sources": [citation]}],
                include_videos=False,
            )
        )

    assert run("Alias", " bench ; BAND", "DOI:10.1000/test")["reused_count"] == 1
    assert not calls
    assert run("Exercise", "band, bench", "PMID:39045714")["warnings"]
    assert db.get_exercise_card("exercise") == original
    refreshed = run("Exercise", "band, bench", "PMID:39045714")["cards"][0]
    assert refreshed["paper_count"] == 2
    assert refreshed["demo_videos"] == [
        {
            "title": "Spanish Squat Setup",
            "channel": "E3 Rehab",
            "url": "https://www.youtube.com/watch?v=abc12345678&t=30s",
        }
    ]
    variant = run("Exercise", "Cable", "PMID:39045714")["cards"][0]
    assert variant["slug"] == "exercise-cable"
    assert run("Exercise", "cable", "PMID:39045714")["reused_count"] == 1
    assert len(calls) == 3
    base = db.get_exercise_card("exercise")
    assert base is not None and base["equipment"] == "Band, bench"


def test_variant_identity_across_aliases_and_returned_slugs(tmp_path: Path) -> None:
    db = RehabDatabase(tmp_path / "variants.db")
    db.upsert_exercise_card(
        name="Exercise",
        aliases=["Alias"],
        body_area="arm",
        equipment="Band",
        cues=["Original"],
        why_it_helps="Original",
    )
    calls = []

    def generate(*, user_prompt: str, **kwargs: object) -> str:
        calls.append(user_prompt)
        return json.dumps(
            {
                "cards": [
                    {
                        "name": "Alias" if len(calls) == 1 else "Exercise",
                        "body_area": "arm",
                        "why_it_helps": "Variant",
                        "cues": ["Updated"],
                    }
                ]
            }
        )

    [prepare] = create_curator_tool(settings=_make_settings(tmp_path), db=db, stage_llm=generate)

    def lookup(name: str, equipment: str, slug: str | None = None) -> str:
        result = json.loads(
            prepare(
                exercises=[{"name": name, "equipment": equipment, "slug": slug}],
                include_videos=False,
            )
        )
        return result["cards"][0]["slug"]

    cable = lookup("Alias", "Cable")
    assert cable == "exercise-cable"
    assert lookup("Exercise", "Cable") == cable
    assert lookup("Exercise", "Band", cable) == "exercise"
    assert lookup("Exercise", "Dumbbell", cable) == "exercise-dumbbell"
    assert lookup("Exercise", "Dumbbell", "exercise") == "exercise-dumbbell"
    assert len(calls) == 2

    # Cards written before canonical names were persisted may still use the alias.
    db.upsert_exercise_card(
        name="Alias",
        slug=cable,
        body_area="arm",
        equipment="Cable",
        cues=["Legacy"],
        why_it_helps="Legacy",
    )
    assert lookup("Exercise", "Cable") == cable
    assert lookup("Alias", "Band", cable) == "exercise"
    assert len(calls) == 2
