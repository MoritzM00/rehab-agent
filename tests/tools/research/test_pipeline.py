"""Offline tests for the 5-stage deterministic clinical research pipeline."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable

import httpx
import pytest

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.extractor import (
    MIN_EXTRACT_PAPER_CHARS,
    MIN_EXTRACT_TRANSCRIPT_CHARS,
    SourceKind,
)
from rehab_agent.tools.research import (
    PipelineStageName,
    StageLLMResponse,
    create_research_tool,
    run_research_pipeline,
)
from rehab_agent.tracing import SimpleTraceHook, read_trace_events, summarize_session_usage
from rehab_agent.web.traces import SubagentParentTracker, trace_event_to_sse

EnvFn = Callable[..., tuple[Settings, RehabDatabase, TopicKnowledgeBase]]
LitFn = Callable[..., tuple[LiteratureClient, httpx.Client]]
YtFn = Callable[..., tuple[YouTubeClient, httpx.Client]]
ArticleFn = Callable[..., str]
LlmMapFn = Callable[..., Callable[..., str | StageLLMResponse]]


@pytest.mark.parametrize("bad_cite", [False, True])
def test_pipeline_only_saves_grounded_synthesis(
    bad_cite: bool,
    research_env: EnvFn,
    mock_lit_client: LitFn,
    mock_yt_client: YtFn,
    article_xml: ArticleFn,
    stage_llm_from_map: LlmMapFn,
) -> None:
    settings, db, kb = research_env()
    long_pmc = "Isometric holds 5x45s at 70% MVIC then HSR 3x10 slow tempo. " * 70
    long_tx = "[0:00] Intro. " + ("[2:10] Side-lying external rotation 3x12 at RPE 7. " * 65)
    assert len(long_pmc) > MIN_EXTRACT_PAPER_CHARS and len(long_tx) > MIN_EXTRACT_TRANSCRIPT_CHARS

    articles = {
        "40100001": article_xml(
            "40100001",
            "Rotator Cuff CPG",
            "2025",
            "Practice Guideline",
            "This clinical practice guideline aims to provide an overview of rotator cuff rehab.",
        ),
        "40100002": article_xml(
            "40100002",
            "Progressive Loading SR",
            "2024",
            "Systematic Review",
            "Results: Progressive resistance loading improved pain and function (p &lt; 0.01).",
            "PMC8010002",
        ),
        "40100003": article_xml(
            "40100003",
            "Short Open-Access RCT",
            "2023",
            "Randomized Controlled Trial",
            "Results: Isometric loading reduced acute pain in n = 40 patients.",
            "PMC8010003",
        ),
        "40100004": article_xml(
            "40100004", "Aquatic Noise", "2014", "Journal Article", "Kinematics."
        ),
        "40100005": article_xml(
            "40100005",
            "Auto-Verified Video Study",
            "2024",
            "Systematic Review",
            "Conclusion: Heavy slow resistance improves tendon stiffness.",
        ),
    }
    lit, lit_http = mock_lit_client(
        db,
        articles=articles,
        search_fn=lambda term: (
            ["40100001", "40100002", "40100004"]
            if "exercise" in term.lower()
            else ["40100002", "40100003"]
        ),
        pmc_bodies={"PMC8010002": long_pmc, "PMC8010003": "Brief protocol: 3x10 holds."},
    )
    yt, yt_http = mock_yt_client(
        db,
        lit,
        {
            "e3Guide0001": (
                "Supraspinatus Rehab Guide",
                "Guide citing https://pubmed.ncbi.nlm.nih.gov/40100005/\n0:00 Intro\n2:10 Phase 1 ER",
            ),
            "e3Noise0002": ("Biceps Video", "Biceps exercises."),
        },
        ["e3Guide0001", "e3Noise0002"],
        long_tx,
    )

    extract_calls: list[SourceKind] = []

    def fake_extractor(
        *, source_kind: SourceKind, source_label: str, raw_text: str, focus: str = ""
    ) -> str:
        extract_calls.append(source_kind)
        if source_kind == "youtube_transcript":
            assert "Chapters:" in raw_text
            return "- [2:10] Side-lying external rotation 3x12 at RPE 7."
        return "- **Dosing:** Isometric 5x45s at 70% MVIC, HSR 3x10."

    stages: list[PipelineStageName] = []
    prompts: dict[PipelineStageName, str] = {}
    fake_llm = stage_llm_from_map(
        {
            "plan_queries": {
                "pubmed_queries": ["supraspinatus exercise", "rotator cuff loading"],
                "youtube_query": "supraspinatus tendinopathy rehab",
                "preferred_youtube_channels": ["E3 Rehab"],
            },
            "triage_sources": {
                "selected_papers": ["PMID:40100001", "PMID:40100002", "PMID:40100003"],
                "full_text_papers": ["PMID:40100002", "PMID:40100003", "PMID:40100001"],
                "selected_video": "YT:e3Guide0001",
            },
            "synthesize_kb": {
                "slug": "supraspinatus-tendinopathy",
                "topic": "Supraspinatus Tendinopathy",
                "body_md": (
                    "## Pathophysiology & Core Rehab Principles\n"
                    "Loading improves pain [PMID:40100002] and stiffness [PMID:40100005]. "
                    "Scope-only CPG noted [PMID:40100001].\n\n"
                    "## Phased Exercise Selection & Progression\n"
                    "Side-lying external rotation 3x12 [YT:e3Guide0001]."
                )
                + (" Bad cite [PMID:99999999]." if bad_cite else ""),
                "cited_sources": [
                    "PMID:40100001",
                    "PMID:40100002",
                    "PMID:40100005",
                    "YT:e3Guide0001",
                ],
            },
        },
        seen_stages=stages,
        seen_prompts=prompts,
    )

    [research_topic] = create_research_tool(
        settings=settings,
        db=db,
        kb=kb,
        literature_client=lit,
        youtube_client=yt,
        source_extractor=fake_extractor,
        stage_llm=fake_llm,
    )
    payload = json.loads(
        research_topic(topic="supraspinatus tendinopathy", clinical_questions="HSR")
    )
    assert payload["status"] == "ok" and payload["pipeline_mode"] == "staged"
    assert stages == ["plan_queries", "triage_sources", "synthesize_kb"]
    if bad_cite:
        assert payload["kb_updated"] is False
        assert payload["summary"] == ""
        assert payload["stripped_unverified"] == ["PMID:99999999"]
        lit_http.close()
        yt_http.close()
        return
    assert payload["kb_updated"] is True and payload["kb_slug"] == "supraspinatus-tendinopathy"
    assert (
        payload["evidence_tier"] == "clinical_practice_guideline" and payload["is_stale"] is False
    )
    assert "PMID:99999999" not in payload["summary"]
    assert "Scope-only abstract" in prompts["triage_sources"]
    assert "ABSTRACT NOTE (STRICT)" in prompts["synthesize_kb"]
    assert (
        set(extract_calls) == {"paper_full_text", "youtube_transcript"} and len(extract_calls) == 2
    )
    source_cits = {s["citation"] for s in payload["verified_sources"]}
    video_cits = {v["citation"] for v in payload["verified_videos"]}
    assert "PMID:40100004" not in source_cits and "YT:e3Noise0002" not in video_cits
    assert source_cits == {"PMID:40100001", "PMID:40100002", "PMID:40100003", "PMID:40100005"}
    depth_by_cit = {s["citation"]: s["evidence_depth"] for s in payload["verified_sources"]}
    assert depth_by_cit == {
        "PMID:40100001": "abstract_only",
        "PMID:40100002": "full_text",
        "PMID:40100003": "full_text",
        "PMID:40100005": "abstract_only",
    }
    assert video_cits == {"YT:e3Guide0001"}
    lit_http.close()
    yt_http.close()


def test_pipeline_json_parse_fallbacks_preserve_user_references(
    research_env: EnvFn,
    mock_lit_client: LitFn,
    mock_yt_client: YtFn,
    article_xml: ArticleFn,
    stage_llm_from_map: LlmMapFn,
) -> None:
    settings, db, kb = research_env()
    articles = {
        "50100001": article_xml(
            "50100001", "Patellar CPG", "2024", "Practice Guideline", "Results: HSR.", "PMC9010001"
        ),
        "50100002": article_xml(
            "50100002", "Patellar SR", "2023", "Systematic Review", "Results: Loading helps."
        ),
        "50100003": article_xml(
            "50100003", "User Ref Study", "2021", "Journal Article", "Results: Isometrics help."
        ),
    }
    seen_queries: list[str] = []

    def search_fn(term: str) -> list[str]:
        seen_queries.append(term)
        return ["50100001", "50100002"]

    lit, lit_http = mock_lit_client(
        db, articles=articles, search_fn=search_fn, pmc_bodies={"PMC9010001": "Short HSR: 3x10."}
    )
    yt, yt_http = mock_yt_client(
        db,
        lit,
        {"e3Patel0001": ("Patellar Rehab", "0:00 Intro\n1:30 Squat")},
        ["e3Patel0001"],
        "Short tx.",
    )
    broken_llm = stage_llm_from_map(
        {
            "plan_queries": "NOT VALID JSON",
            "triage_sources": "NOT VALID JSON",
            "synthesize_kb": "## Core Principles\nHSR & isometrics [PMID:50100001] [PMID:50100003] [YT:e3Patel0001].",
        }
    )

    out = json.loads(
        run_research_pipeline(
            topic="patellar tendinopathy",
            user_references=["PMID:50100003"],
            settings=settings,
            db=db,
            kb=kb,
            literature_client=lit,
            youtube_client=yt,
            stage_llm=broken_llm,
        )
    )
    assert out["status"] == "ok" and out["kb_updated"] is True
    assert any(
        "patellar tendinopathy" in q.lower() and '"practice guideline"[pt]' in q.lower()
        for q in seen_queries
    )
    assert any("patellar tendinopathy exercise" in q.lower() for q in seen_queries)
    assert {"PMID:50100001", "PMID:50100003"}.issubset(
        {s["citation"] for s in out["verified_sources"]}
    )
    assert [v["citation"] for v in out["verified_videos"]] == ["YT:e3Patel0001"]
    lit_http.close()
    yt_http.close()


def test_pipeline_mid_run_cancellation_and_extractor_cancellation(
    research_env: EnvFn,
    mock_lit_client: LitFn,
    article_xml: ArticleFn,
    stage_llm_from_map: LlmMapFn,
) -> None:
    settings, db, kb = research_env(youtube_api_key=None)
    trace_hook = SimpleTraceHook(
        session_id="pipe-cancel", traces_dir=settings.traces_dir, show_in_cli=False
    )
    cancel = threading.Event()
    trace_hook.active_cancel_signal = cancel

    def cancelling_llm(
        *, stage: PipelineStageName, system_prompt: str, user_prompt: str, temperature: float = 0.1
    ) -> str:
        if stage == "plan_queries":
            cancel.set()
            return json.dumps({"pubmed_queries": ["achilles rehab"], "youtube_query": "achilles"})
        raise AssertionError("Should not run later stages after cancel_signal")

    out = json.loads(
        run_research_pipeline(
            topic="achilles tendinopathy",
            settings=settings,
            db=db,
            kb=kb,
            stage_llm=cancelling_llm,
            parent_trace_hook=trace_hook,
        )
    )
    assert out["status"] == "error" and "cancelled" in out["error"].lower()
    assert kb.list_topics() == []
    ends = [
        e
        for e in read_trace_events(trace_hook.trace_file, limit=None)
        if e.get("event") == "subagent_invocation_end"
    ]
    assert len(ends) == 1 and ends[0]["stop_reason"] == "cancelled"

    lit, lit_http = mock_lit_client(
        db,
        articles={
            "70100001": article_xml(
                "70100001",
                "Plantar SR",
                "2024",
                "Systematic Review",
                "Results: helps.",
                "PMC7010001",
            )
        },
        search_fn=lambda _t: ["70100001"],
        pmc_bodies={"PMC7010001": "Detailed HSR protocol text. " * 140},
    )

    def cancel_extractor(
        *, source_kind: SourceKind, source_label: str, raw_text: str, focus: str = ""
    ) -> str:
        raise OperationCancelledError("cancelled in extractor")

    cancel_res = json.loads(
        run_research_pipeline(
            topic="plantar fasciopathy",
            settings=settings,
            db=db,
            kb=kb,
            literature_client=lit,
            source_extractor=cancel_extractor,
            stage_llm=stage_llm_from_map(
                {
                    "plan_queries": {"pubmed_queries": ["plantar"], "youtube_query": "plantar"},
                    "triage_sources": {
                        "selected_papers": ["PMID:70100001"],
                        "full_text_papers": ["PMID:70100001"],
                        "selected_video": None,
                    },
                }
            ),
        )
    )
    assert cancel_res["status"] == "error" and "cancelled" in cancel_res["error"].lower()
    lit_http.close()


def test_pipeline_missing_youtube_key_and_partial_failures_resilience(
    research_env: EnvFn,
    mock_lit_client: LitFn,
    article_xml: ArticleFn,
    stage_llm_from_map: LlmMapFn,
) -> None:
    settings, db, kb = research_env(youtube_api_key=None)
    lit, lit_http = mock_lit_client(
        db,
        articles={
            "60100001": article_xml(
                "60100001",
                "Achilles SR",
                "2024",
                "Systematic Review",
                "Results: Calf loading helps.",
                "PMC7010001",
            )
        },
        search_fn=lambda term: 500 if "broken" in term.lower() else ["60100001"],
        pmc_bodies={"PMC7010001": "Heavy slow resistance calf raises 3x12 progression. " * 70},
    )

    def broken_extractor(
        *, source_kind: SourceKind, source_label: str, raw_text: str, focus: str = ""
    ) -> str:
        raise RuntimeError("extractor 503")

    seen_prompts: dict[PipelineStageName, str] = {}
    out = json.loads(
        run_research_pipeline(
            topic="achilles tendinopathy",
            settings=settings,
            db=db,
            kb=kb,
            literature_client=lit,
            source_extractor=broken_extractor,
            stage_llm=stage_llm_from_map(
                {
                    "plan_queries": {
                        "pubmed_queries": ["achilles broken", "achilles loading"],
                        "youtube_query": "achilles",
                    },
                    "triage_sources": {
                        "selected_papers": ["PMID:60100001"],
                        "full_text_papers": ["PMID:60100001"],
                        "selected_video": None,
                    },
                    "synthesize_kb": {
                        "slug": "achilles-tendinopathy",
                        "topic": "Achilles Tendinopathy",
                        "body_md": "## Core Principles\nProgressive calf loading helps [PMID:60100001].",
                        "cited_sources": ["PMID:60100001"],
                    },
                },
                seen_prompts=seen_prompts,
            ),
        )
    )
    assert "raw_fallback" in seen_prompts["synthesize_kb"]
    assert out["status"] == "ok" and out["kb_updated"] is True
    assert [s["citation"] for s in out["verified_sources"]] == ["PMID:60100001"]
    assert out["verified_videos"] == []
    assert any("500" in w or "failed" in w for w in out.get("warnings", []))
    assert any("Paper extractor failed" in w for w in out.get("warnings", []))
    lit_http.close()


def test_pipeline_trace_events_usage_aggregation_and_sse_nesting(
    research_env: EnvFn,
    mock_lit_client: LitFn,
    article_xml: ArticleFn,
    run_within_coach_turn: Callable[[SimpleTraceHook, str, Callable[[], str]], str],
    stage_llm_from_map: LlmMapFn,
    metered_response: Callable[..., StageLLMResponse],
) -> None:
    settings, db, kb = research_env(youtube_api_key=None)
    sse_events: list[tuple[str, dict[str, object]]] = []
    tracker = SubagentParentTracker()
    parent_hook = SimpleTraceHook(
        session_id="pipe-trace",
        traces_dir=settings.traces_dir,
        show_in_cli=False,
        event_listener=lambda p: (
            sse_events.append(t) if (t := trace_event_to_sse(p, tracker)) is not None else None
        ),
    )
    lit, lit_http = mock_lit_client(
        db,
        articles={
            "70100002": article_xml(
                "70100002", "Plantar Review", "2024", "Systematic Review", "Results: helps."
            )
        },
        search_fn=lambda _t: ["70100002"],
    )
    metered_llm = stage_llm_from_map(
        {
            "plan_queries": metered_response(
                {"pubmed_queries": ["plantar fasciopathy"], "youtube_query": "plantar"}, 100, 40, 10
            ),
            "triage_sources": metered_response(
                {
                    "selected_papers": ["PMID:70100002"],
                    "full_text_papers": [],
                    "selected_video": None,
                },
                250,
                50,
                20,
            ),
            "synthesize_kb": metered_response(
                {
                    "slug": "plantar-fasciopathy",
                    "topic": "Plantar Fasciopathy",
                    "body_md": "## Core Principles\nHigh-load training helps [PMID:70100002].",
                    "cited_sources": ["PMID:70100002"],
                },
                500,
                200,
                30,
                700,
            ),
        }
    )

    [research_topic] = create_research_tool(
        settings=settings,
        db=db,
        kb=kb,
        literature_client=lit,
        parent_trace_hook=parent_hook,
        stage_llm=metered_llm,
    )
    raw = run_within_coach_turn(
        parent_hook, "tu-coach-r", lambda: research_topic(topic="plantar fasciopathy")
    )
    assert json.loads(raw)["status"] == "ok"

    events = read_trace_events(parent_hook.trace_file, limit=None)
    sub_starts = [e for e in events if e.get("event") == "tool_start" and e.get("is_subagent")]
    expected_stages = [
        "plan_queries",
        "search_sources",
        "triage_sources",
        "extract_sources",
        "save_topic_kb",
    ]
    assert [e["tool_name"] for e in sub_starts] == expected_stages
    sub_sse = [d for ev, d in sse_events if ev == "tool_start" and d.get("is_subagent")]
    assert [d["tool_name"] for d in sub_sse] == [f"researcher:{n}" for n in expected_stages]
    assert all(d["parent_tool_use_id"] == "tu-coach-r" for d in sub_sse)

    usage = summarize_session_usage(parent_hook.trace_file)
    assert usage["totals"]["subagent_tokens"] == 1140
    assert usage["totals"]["total_tokens"] == 1640
    assert usage["totals"]["cache_read_tokens"] == 60
    assert usage["turns"][0]["total_tokens"] == 1640
    lit_http.close()
