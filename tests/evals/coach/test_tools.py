import json
from pathlib import Path
from typing import Never

import pytest

from evals.coach.seed import seed
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.tools.curator import create_curator_tool
from rehab_agent.tools.curator.prompts import ExerciseRequest
from rehab_agent.tools.curator.reuse import resolve_variant
from rehab_agent.tools.memory import create_memory_tools


def test_reuse_without_inference_or_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib = seed(tmp_path)
    settings = Settings(gemini_api_key="", gemini_model_id="offline", data_dir=tmp_path)
    youtube = YouTubeClient(lib.db, api_key="offline")

    def unexpected(*args: object, **kwargs: object) -> Never:
        pytest.fail("Reuse attempted an external call")

    monkeypatch.setattr(youtube, "search_videos", unexpected)
    monkeypatch.setattr(youtube, "get_video", unexpected)
    (prepare,) = create_curator_tool(
        settings=settings, db=lib.db, youtube_client=youtube, stage_llm=unexpected
    )
    name = "Banded Shoulder External Rotation"
    request = {
        "name": name,
        "body_area": "shoulder",
        "equipment": "resistance band",
        "cited_sources": ["PMID:28630217"],
        "demo_videos": ["YT:1Wy8jh4QQH8@305"],
    }
    result = json.loads(prepare(exercises=[request]))
    assert result["reused_count"] == 1 and result["curated_count"] == 0
    (card,) = result["cards"]
    assert card["action"] == "reused"
    assert card["slug"] == lib.manifest.reuse_slug == "banded-shoulder-external-rotation"
    assert card["paper_count"] and card["demo_videos"][0]["url"].endswith("&t=305s")
    variant, existing = resolve_variant(
        lib.db, ExerciseRequest(name=name, body_area="shoulder", equipment="cable")
    )
    assert existing is None and variant.slug != card["slug"]


def test_seeded_citations_pass_scripted_audit(tmp_path: Path) -> None:
    lib = seed(tmp_path)
    condition = lib.db.upsert_condition(diagnosis="Shoulder impingement", body_area="shoulder")
    prompts: list[str] = []

    def respond(*, user_prompt: str, **kwargs: object) -> str:
        prompts.append(user_prompt)
        return '{"status":"pass","critical_violations":[],"warnings":[]}'

    tools = {t.tool_name: t for t in create_memory_tools(lib.db, stage_llm=respond)}
    receipt = json.loads(
        tools["save_rehab_plan"](
            condition_id=condition["id"],
            title="Synthetic plan",
            understanding_md="Exercise evidence [PMID:28630217]. Rotation example [YT:1Wy8jh4QQH8].",
            cited_sources=lib.manifest.cited_sources,
            phases=[
                {
                    "name": "Practice",
                    "exercises": [
                        {
                            "exercise_slug": lib.manifest.reuse_slug,
                            "prescription": "2 sets of 8 repetitions twice weekly",
                            "effort_pain_target": "Light effort",
                        }
                    ],
                }
            ],
        )
    )
    assert len(prompts) == 1
    assert receipt["status"] == "saved" and receipt["verification_status"] == "passed"
    assert receipt["plan"]["verified_sources"] and receipt["plan"]["verified_videos"]
    assert lib.db.get_latest_plan(condition["id"]) is not None
