"""Shared offline fixtures and HTTP mock helpers for research pipeline tests."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, cast

import httpx
import pytest
from strands.hooks.events import (
    AfterInvocationEvent,
    AfterToolCallEvent,
    BeforeInvocationEvent,
    BeforeToolCallEvent,
)

from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.research import PipelineStageName, StageLLMResponse
from rehab_agent.tracing import SimpleTraceHook


class EnvFactory(Protocol):
    def __call__(
        self, *, youtube_api_key: str | None = "yt-test-key"
    ) -> tuple[Settings, RehabDatabase, TopicKnowledgeBase]: ...


class LitClientFactory(Protocol):
    def __call__(
        self,
        db: RehabDatabase,
        *,
        articles: dict[str, str],
        search_fn: Callable[[str], list[str] | int],
        pmc_bodies: dict[str, str] | None = None,
    ) -> tuple[LiteratureClient, httpx.Client]: ...


class YtClientFactory(Protocol):
    def __call__(
        self,
        db: RehabDatabase,
        lit: LiteratureClient,
        videos: dict[str, tuple[str, str]],
        search_ids: list[str],
        transcript: str,
    ) -> tuple[YouTubeClient, httpx.Client]: ...


def make_pubmed_article_xml(
    pmid: str,
    title: str,
    year: str,
    pub_type: str,
    abstract: str,
    pmcid: str | None = None,
) -> str:
    """Build a minimal PubMed efetch XML article block."""
    ids = f'<ArticleId IdType="pubmed">{pmid}</ArticleId>'
    if pmcid:
        ids += f'<ArticleId IdType="pmc">{pmcid}</ArticleId>'
    return (
        f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article>"
        f"<Journal><Title>JOSPT</Title><JournalIssue><PubDate><Year>{year}</Year></PubDate></JournalIssue></Journal>"
        f"<ArticleTitle>{title}</ArticleTitle><Abstract><AbstractText>{abstract}</AbstractText></Abstract>"
        f"<PublicationTypeList><PublicationType>{pub_type}</PublicationType></PublicationTypeList>"
        f"</Article></MedlineCitation><PubmedData><ArticleIdList>{ids}</ArticleIdList></PubmedData></PubmedArticle>"
    )


def make_pmc_xml(pmcid: str, body: str) -> str:
    """Build a minimal PMC open-access XML document."""
    return (
        '<?xml version="1.0"?><pmc-articleset><article><front><article-meta>'
        f'<article-id pub-id-type="pmc">{pmcid}</article-id></article-meta></front>'
        f"<body><sec><title>Methods</title><p>{body}</p></sec></body></article></pmc-articleset>"
    )


class ArticleXmlFactory(Protocol):
    def __call__(
        self,
        pmid: str,
        title: str,
        year: str,
        pub_type: str,
        abstract: str,
        pmcid: str | None = None,
    ) -> str: ...


@pytest.fixture
def article_xml() -> ArticleXmlFactory:
    return make_pubmed_article_xml


@pytest.fixture
def research_env(tmp_path: Path) -> EnvFactory:
    def _factory(
        *, youtube_api_key: str | None = "yt-test-key"
    ) -> tuple[Settings, RehabDatabase, TopicKnowledgeBase]:
        settings = Settings(
            gemini_api_key="gemini-test-key",
            gemini_model_id="gemini-main-test",
            gemini_research_model_id="gemini-research-test",
            youtube_api_key=youtube_api_key,
            data_dir=tmp_path / "data",
        )
        settings.ensure_dirs()
        db = RehabDatabase(settings.db_path)
        return settings, db, TopicKnowledgeBase(db, settings.kb_dir)

    return _factory


@pytest.fixture
def mock_lit_client() -> LitClientFactory:
    def _factory(
        db: RehabDatabase,
        *,
        articles: dict[str, str],
        search_fn: Callable[[str], list[str] | int],
        pmc_bodies: dict[str, str] | None = None,
    ) -> tuple[LiteratureClient, httpx.Client]:
        def handler(req: httpx.Request) -> httpx.Response:
            if "esearch.fcgi" in str(req.url):
                res = search_fn(req.url.params.get("term", ""))
                if isinstance(res, int):
                    return httpx.Response(res, text="error")
                return httpx.Response(200, json={"esearchresult": {"idlist": res}})
            if req.url.params.get("db") == "pmc":
                pmcid = req.url.params.get("id", "")
                return httpx.Response(
                    200, text=make_pmc_xml(pmcid, (pmc_bodies or {}).get(pmcid, ""))
                )
            ids = req.url.params.get("id", "").split(",")
            xml = "".join(articles[i] for i in ids if i in articles)
            return httpx.Response(
                200, text=f'<?xml version="1.0"?><PubmedArticleSet>{xml}</PubmedArticleSet>'
            )

        http = httpx.Client(transport=httpx.MockTransport(handler))
        return LiteratureClient(db, http_client=http, max_retries=0), http

    return _factory


@pytest.fixture
def mock_yt_client() -> YtClientFactory:
    def _factory(
        db: RehabDatabase,
        lit: LiteratureClient,
        videos: dict[str, tuple[str, str]],
        search_ids: list[str],
        transcript: str,
    ) -> tuple[YouTubeClient, httpx.Client]:
        items = {
            vid: {
                "id": vid,
                "snippet": {
                    "title": title,
                    "channelId": "UC_E3REHAB_000000000001",
                    "channelTitle": "E3 Rehab",
                    "publishedAt": "2024-06-15T00:00:00Z",
                    "description": desc,
                },
                "contentDetails": {"duration": "PT12M30S"},
            }
            for vid, (title, desc) in videos.items()
        }

        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if "youtube/v3/channels" in url:
                return httpx.Response(200, json={"items": [{"id": "UC_E3REHAB_000000000001"}]})
            if "youtube/v3/search" in url:
                return httpx.Response(
                    200, json={"items": [{"id": {"videoId": v}} for v in search_ids]}
                )
            if "youtube/v3/videos" in url:
                ids = (req.url.params.get("id") or "").split(",")
                return httpx.Response(200, json={"items": [items[i] for i in ids if i in items]})
            return httpx.Response(404)

        http = httpx.Client(transport=httpx.MockTransport(handler))
        client = YouTubeClient(
            db,
            api_key="yt-test-key",
            literature_client=lit,
            http_client=http,
            transcript_fetcher=lambda _v, _l: (transcript, "en"),
        )
        return client, http

    return _factory


@pytest.fixture
def run_within_coach_turn() -> Callable[[SimpleTraceHook, str, Callable[[], str]], str]:
    """Run a tool callback wrapped in simulated Coach invocation + research_topic tool events."""

    def _run(hook: SimpleTraceHook, tool_use_id: str, fn: Callable[[], str]) -> str:
        hook.on_before_invocation(cast(BeforeInvocationEvent, SimpleNamespace()))
        hook.on_before_tool(
            cast(
                BeforeToolCallEvent,
                SimpleNamespace(
                    tool_use={"toolUseId": tool_use_id, "name": "research_topic", "input": {}}
                ),
            )
        )
        raw = fn()
        hook.on_after_tool(
            cast(
                AfterToolCallEvent,
                SimpleNamespace(
                    tool_use={"toolUseId": tool_use_id, "name": "research_topic"},
                    duration=0.4,
                    result={"status": "success", "content": [{"text": raw}]},
                    exception=None,
                ),
            )
        )
        hook.on_after_invocation(
            cast(
                AfterInvocationEvent,
                SimpleNamespace(
                    result=SimpleNamespace(
                        stop_reason="end_turn",
                        metrics=SimpleNamespace(
                            latest_agent_invocation=SimpleNamespace(
                                usage={"inputTokens": 400, "outputTokens": 100, "totalTokens": 500},
                                cycles=[1, 2],
                            ),
                            latest_context_size=900,
                        ),
                    )
                ),
            )
        )
        return raw

    return _run


@pytest.fixture
def stage_llm_from_map() -> Callable[..., Callable[..., str | StageLLMResponse]]:
    """Build an offline StageLLMCallable from a dict of stage -> JSON payload/string/response."""

    def _builder(
        responses: dict[PipelineStageName, dict[str, object] | str | StageLLMResponse],
        *,
        seen_stages: list[PipelineStageName] | None = None,
        seen_prompts: dict[PipelineStageName, str] | None = None,
    ) -> Callable[..., str | StageLLMResponse]:
        def _call(
            *,
            stage: PipelineStageName,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
        ) -> str | StageLLMResponse:
            if seen_stages is not None:
                seen_stages.append(stage)
            if seen_prompts is not None:
                seen_prompts[stage] = user_prompt
            val = responses[stage]
            return json.dumps(val) if isinstance(val, dict) else val

        return _call

    return _builder


@pytest.fixture
def metered_response() -> Callable[..., StageLLMResponse]:
    """Build a StageLLMResponse carrying JSON payload text and token usage counts."""

    def _build(
        payload: dict[str, object], inp: int, out: int, cache: int = 0, ctx: int | None = None
    ) -> StageLLMResponse:
        return StageLLMResponse(
            json.dumps(payload),
            {
                "input_tokens": inp,
                "output_tokens": out,
                "total_tokens": inp + out,
                "cache_read_tokens": cache,
                "context_size": ctx,
            },
        )

    return _build
