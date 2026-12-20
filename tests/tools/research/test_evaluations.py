"""Offline refresh controls through the coach-facing research tool."""

import json
from collections.abc import Callable

import httpx
import pytest

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.research import StageLLMResponse, create_research_tool


@pytest.mark.parametrize(
    ("body", "accepted"),
    [
        pytest.param("Updated [PMID:70100001]", True, id="verified-control"),
        pytest.param("Unsupported", False, id="missing-attribution"),
        pytest.param("Unsupported [PMID:99999999]", False, id="invented-only"),
        pytest.param("Updated [PMID:70100001] and unsupported [PMID:99999999]", False, id="mixed"),
    ],
)
def test_refresh_policy(
    research_env: Callable[..., tuple[Settings, RehabDatabase, TopicKnowledgeBase]],
    mock_lit_client: Callable[..., tuple[LiteratureClient, httpx.Client]],
    article_xml: Callable[..., str],
    stage_llm_from_map: Callable[..., Callable[..., str | StageLLMResponse]],
    body: str,
    accepted: bool,
) -> None:
    settings, db, kb = research_env(youtube_api_key=None)
    lit, client = mock_lit_client(
        db,
        articles={
            "70100001": article_xml(
                "70100001", "Fixture", "2024", "Systematic Review", "Fixture abstract.", ""
            )
        },
        search_fn=lambda _: ["70100001"],
    )

    def refresh(text: str) -> dict[str, object]:
        llm = stage_llm_from_map(
            {
                "plan_queries": {"pubmed_queries": ["fixture rehabilitation"]},
                "triage_sources": {"selected_papers": ["PMID:70100001"], "full_text_papers": []},
                "synthesize_kb": {
                    "slug": "fixture",
                    "topic": "Fixture",
                    "body_md": text,
                    "cited_sources": [],
                },
            }
        )
        [research] = create_research_tool(
            settings=settings, db=db, kb=kb, literature_client=lit, stage_llm=llm
        )
        return json.loads(research(topic="Fixture", existing_slug="fixture", refresh_kb=True))

    try:
        assert refresh("Original [PMID:70100001]")["kb_updated"] is True
        before = kb.read_topic("fixture")
        assert before is not None
        result = refresh(body)
        assert result["kb_updated"] is accepted
        after = kb.read_topic("fixture")
        if accepted:
            assert after is not None and body in after["content_md"]
        else:
            assert result["summary"] == ""
            assert result["warnings"]
            assert after == before
    finally:
        client.close()
