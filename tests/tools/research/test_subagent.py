"""Offline unit tests for the stateless Researcher sub-agent and `research_topic` tool."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from strands.hooks.registry import HookProvider

from rehab_agent.config import (
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GEMINI_RESEARCH_MODEL_ID,
    Settings,
    load_settings,
)
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.memory import create_memory_tools
from rehab_agent.tools.research import (
    ResearchCancelledError,
    ResearchGuardHook,
    build_research_prompt,
    create_research_agent,
    create_research_tool,
)
from rehab_agent.tracing import SimpleTraceHook


def _make_settings(tmp_path: Path, *, research_model_id: str | None = None) -> Settings:
    settings = Settings(
        gemini_api_key="fake-test-key",
        gemini_model_id=DEFAULT_GEMINI_MODEL_ID,
        gemini_research_model_id=research_model_id,
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    return settings


def test_settings_model_defaults_and_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("GEMINI_MODEL_ID", raising=False)
    monkeypatch.delenv("GEMINI_RESEARCH_MODEL_ID", raising=False)
    monkeypatch.delenv("GEMINI_EXTRACTOR_MODEL_ID", raising=False)
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path / "data"))

    default_settings = load_settings(env_path=tmp_path / "missing.env")
    assert default_settings.gemini_model_id == "gemini-4-hydrogen"
    assert default_settings.research_model_id == "gemini-3.8-flash"
    assert default_settings.extractor_model_id == "gemini-3.8-flash"
    assert default_settings.gemini_model_id == DEFAULT_GEMINI_MODEL_ID
    assert default_settings.research_model_id == DEFAULT_GEMINI_RESEARCH_MODEL_ID

    # Blank values also fall back to the respective defaults.
    monkeypatch.setenv("GEMINI_MODEL_ID", "   ")
    monkeypatch.setenv("GEMINI_RESEARCH_MODEL_ID", "   ")
    blank_settings = load_settings(env_path=tmp_path / "missing.env")
    assert blank_settings.gemini_model_id == DEFAULT_GEMINI_MODEL_ID
    assert blank_settings.research_model_id == DEFAULT_GEMINI_RESEARCH_MODEL_ID

    # Overriding GEMINI_MODEL_ID keeps the independent default research model.
    monkeypatch.setenv("GEMINI_MODEL_ID", "gemini-main")
    monkeypatch.delenv("GEMINI_RESEARCH_MODEL_ID", raising=False)
    main_override = load_settings(env_path=tmp_path / "missing.env")
    assert main_override.gemini_model_id == "gemini-main"
    assert main_override.research_model_id == DEFAULT_GEMINI_RESEARCH_MODEL_ID

    # Direct Settings construction with gemini_research_model_id=None falls back to default.
    direct_settings = _make_settings(tmp_path, research_model_id=None)
    assert direct_settings.research_model_id == DEFAULT_GEMINI_RESEARCH_MODEL_ID

    # Overriding GEMINI_RESEARCH_MODEL_ID uses the configured model (and extractor inherits it).
    monkeypatch.setenv("GEMINI_RESEARCH_MODEL_ID", "gemini-research-pro")
    override_settings = load_settings(env_path=tmp_path / "missing.env")
    assert override_settings.research_model_id == "gemini-research-pro"
    assert override_settings.extractor_model_id == "gemini-research-pro"

    # Overriding GEMINI_EXTRACTOR_MODEL_ID independently overrides only the extractor model.
    monkeypatch.setenv("GEMINI_EXTRACTOR_MODEL_ID", "gemini-flash-lite")
    extractor_override = load_settings(env_path=tmp_path / "missing.env")
    assert extractor_override.research_model_id == "gemini-research-pro"
    assert extractor_override.extractor_model_id == "gemini-flash-lite"


def test_create_research_agent_is_stateless_and_has_isolated_tools(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, research_model_id="gemini-research-model")
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    captured_tools: list[Any] = []
    captured_hooks: list[HookProvider] = []

    def fake_factory(tools: list[Any], hooks: list[HookProvider]) -> Any:
        captured_tools.extend(tools)
        captured_hooks.extend(hooks)
        agent = create_research_agent(settings=settings, tools=tools, hooks=hooks)
        assert agent._session_manager is None
        assert agent.agent_id == "researcher"
        return lambda prompt: "Summary complete."

    trace_hook = SimpleTraceHook(
        session_id="iso-check",
        traces_dir=settings.traces_dir,
        show_in_cli=False,
    )
    [research_topic] = create_research_tool(
        settings=settings,
        db=db,
        kb=kb,
        parent_trace_hook=trace_hook,
        agent_factory=fake_factory,
    )

    raw = research_topic(topic="supraspinatus tendinopathy")
    result = json.loads(raw)
    assert result["status"] == "ok"

    tool_names = {t.tool_name for t in captured_tools}
    assert tool_names == {
        "search_pubmed",
        "fetch_paper_details",
        "fetch_papers",
        "fetch_paper_full_text",
        "list_trusted_youtube_channels",
        "search_youtube",
        "get_youtube_video",
        "search_local_knowledge",
        "list_topic_kbs",
        "read_topic_kb",
        "save_topic_kb",
    }
    # Strictly no patient memory tools exposed to the Researcher sub-agent.
    assert not tool_names.intersection(
        {
            "get_patient_overview",
            "get_condition_details",
            "save_condition",
            "save_rehab_plan",
            "log_checkin",
        }
    )
    assert any(isinstance(h, SimpleTraceHook) and h.is_subagent for h in captured_hooks)
    assert any(isinstance(h, ResearchGuardHook) for h in captured_hooks)


def test_research_topic_persists_kb_and_grounds_parent_save_rehab_plan(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    trace_hook = SimpleTraceHook(
        session_id="grounding-check",
        traces_dir=settings.traces_dir,
        show_in_cli=False,
    )

    captured_prompts: list[str] = []

    def fake_factory(tools: list[Any], hooks: list[HookProvider]) -> Any:
        tools_by_name = {t.tool_name: t for t in tools}
        guard = next(h for h in hooks if isinstance(h, ResearchGuardHook))

        def _run(prompt: str) -> str:
            captured_prompts.append(prompt)
            # Simulate researcher caching a PubMed guideline and saving the Topic KB.
            db.cache_paper(
                {
                    "pmid": "35123456",
                    "doi": "10.2519/jospt.2022.1234",
                    "title": "Rotator Cuff Tendinopathy Clinical Practice Guideline",
                    "authors": "Smith A et al.",
                    "journal": "JOSPT",
                    "pub_year": "2022",
                    "pub_types": "Practice Guideline",
                    "abstract": "Progressive tendon loading improves pain and function.",
                    "url": "https://pubmed.ncbi.nlm.nih.gov/35123456/",
                }
            )
            save_raw = tools_by_name["save_topic_kb"](
                topic="Supraspinatus Tendinopathy",
                slug="supraspinatus-tendinopathy",
                body_md=(
                    "## Core Rehab Principles\n"
                    "Progressive resistance loading is first-line care [PMID:35123456]."
                ),
                cited_sources=["PMID:35123456"],
            )
            guard.on_after_tool(
                cast(
                    Any,
                    SimpleNamespace(
                        tool_use={"name": "save_topic_kb"},
                        result={"status": "success", "content": [{"text": save_raw}]},
                        exception=None,
                    ),
                )
            )
            return "Saved KB `supraspinatus-tendinopathy` with guideline [PMID:35123456]."

        return _run

    [research_topic] = create_research_tool(
        settings=settings,
        db=db,
        kb=kb,
        parent_trace_hook=trace_hook,
        agent_factory=fake_factory,
    )

    raw = research_topic(
        topic="supraspinatus tendinopathy",
        clinical_questions="isometric vs isotonic loading",
        user_references=["PMID:35123456"],
    )
    payload = json.loads(raw)
    assert payload["status"] == "ok"
    assert payload["kb_updated"] is True
    assert payload["kb_slug"] == "supraspinatus-tendinopathy"
    assert payload["evidence_tier"] == "clinical_practice_guideline"
    assert [s["citation"] for s in payload["verified_sources"]] == ["PMID:35123456"]
    assert "PMID:35123456" in captured_prompts[0]

    # Parent Rehab Agent can immediately save a rehab plan using the citation cached by Researcher.
    memory_tools = {t.tool_name: t for t in create_memory_tools(db)}
    cond = json.loads(
        memory_tools["save_condition"](
            diagnosis="Supraspinatus tendinopathy",
            body_area="shoulder",
            side="right",
        )
    )["condition"]
    plan_res = json.loads(
        memory_tools["save_rehab_plan"](
            condition_id=cond["id"],
            title="Supraspinatus Phase 1",
            understanding_md="Graded tendon loading [PMID:35123456].",
            action_plan_md="Isometric external rotation holds.",
            cited_sources=["PMID:35123456"],
        )
    )
    assert plan_res["status"] == "saved"
    assert plan_res["plan"]["verified_sources"][0]["pmid"] == "35123456"


def test_research_guard_budget_and_cancellation(tmp_path: Path) -> None:
    cancel_signal = threading.Event()
    guard = ResearchGuardHook(max_tool_calls=2, cancel_signal=cancel_signal)

    ev1 = cast(Any, SimpleNamespace(tool_use={"name": "search_pubmed"}, cancel_tool=False))
    guard.on_before_tool(ev1)
    assert ev1.cancel_tool is False

    ev2 = cast(Any, SimpleNamespace(tool_use={"name": "fetch_paper_details"}, cancel_tool=False))
    guard.on_before_tool(ev2)
    assert ev2.cancel_tool is False

    # 3rd call exceeds max_tool_calls=2 and sets cancel_tool message so model wraps up cleanly.
    ev3 = cast(Any, SimpleNamespace(tool_use={"name": "search_youtube"}, cancel_tool=False))
    guard.on_before_tool(ev3)
    assert isinstance(ev3.cancel_tool, str)
    assert "budget reached" in ev3.cancel_tool

    # One grace call for save_topic_kb is allowed right after the budget if no KB was saved yet.
    grace_guard = ResearchGuardHook(max_tool_calls=1)
    g1 = cast(Any, SimpleNamespace(tool_use={"name": "search_pubmed"}, cancel_tool=False))
    grace_guard.on_before_tool(g1)
    assert g1.cancel_tool is False
    g2 = cast(Any, SimpleNamespace(tool_use={"name": "save_topic_kb"}, cancel_tool=False))
    grace_guard.on_before_tool(g2)
    assert g2.cancel_tool is False
    g3 = cast(Any, SimpleNamespace(tool_use={"name": "save_topic_kb"}, cancel_tool=False))
    grace_guard.on_before_tool(g3)
    assert isinstance(g3.cancel_tool, str)

    # Active cancel_signal raises ResearchCancelledError immediately.
    cancel_signal.set()
    ev4 = cast(Any, SimpleNamespace(tool_use={"name": "search_pubmed"}, cancel_tool=False))
    with pytest.raises(ResearchCancelledError):
        guard.on_before_tool(ev4)


def test_research_topic_handles_errors_empty_topic_and_cancel_signal(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    trace_hook = SimpleTraceHook(
        session_id="error-check",
        traces_dir=settings.traces_dir,
        show_in_cli=False,
    )

    def failing_factory(tools: list[Any], hooks: list[HookProvider]) -> Any:
        def _boom(prompt: str) -> str:
            raise RuntimeError("network timeout")

        return _boom

    [research_topic] = create_research_tool(
        settings=settings,
        db=db,
        kb=kb,
        parent_trace_hook=trace_hook,
        agent_factory=failing_factory,
    )

    empty_res = json.loads(research_topic(topic="   "))
    assert empty_res["status"] == "error"

    err_res = json.loads(research_topic(topic="patellar tendinopathy"))
    assert err_res["status"] == "error"
    assert "network timeout" in err_res["error"]

    cancel = threading.Event()
    cancel.set()
    trace_hook.active_cancel_signal = cancel
    cancel_res = json.loads(research_topic(topic="patellar tendinopathy"))
    assert cancel_res["status"] == "error"
    assert "cancelled" in cancel_res["error"].lower()


def test_build_research_prompt_formats_optional_fields() -> None:
    prompt = build_research_prompt(
        topic="lateral epicondylalgia",
        clinical_questions="heavy slow resistance vs eccentrics",
        existing_slug="tennis-elbow",
        user_references=["PMID:12345678", "https://youtu.be/abc12345678"],
        refresh_kb=True,
    )
    assert "lateral epicondylalgia" in prompt
    assert "heavy slow resistance vs eccentrics" in prompt
    assert "tennis-elbow" in prompt
    assert "refresh required" in prompt
    assert "PMID:12345678" in prompt
    assert "https://youtu.be/abc12345678" in prompt
