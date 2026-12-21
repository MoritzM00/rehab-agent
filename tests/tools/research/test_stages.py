"""Model stage accounting, fallback and cancellation without provider calls."""

from unittest.mock import Mock

import pytest

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.tools.research.pipeline.llm import PipelineTraceEmitter, StageLLMResponse
from rehab_agent.tools.research.pipeline.models import PipelineDiagnostics, SearchStageResult
from rehab_agent.tools.research.pipeline.stages import ResearchStages


def test_planning_accounts_for_returned_usage_and_skips_empty_triage() -> None:
    diagnostics = PipelineDiagnostics()
    llm = Mock(
        return_value=StageLLMResponse(
            '{"pubmed_queries":["shoulder rehabilitation"],"youtube_query":"shoulder rehab"}',
            {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13},
        )
    )
    stages = ResearchStages("shoulder", "", "", llm, PipelineTraceEmitter(None), diagnostics)
    plan = stages.plan_queries([])
    triage = stages.triage_sources(SearchStageResult([], [], [], [], {}, []))

    assert not plan.used_fallback
    assert diagnostics.pubmed_queries == plan.pubmed_queries
    assert not triage.selected_papers
    assert not stages.warnings
    assert diagnostics.llm_calls == llm.call_count == 1
    assert diagnostics.total_tokens == 13


def test_planning_distinguishes_failed_calls_from_cancellation() -> None:
    diagnostics = PipelineDiagnostics()
    llm = Mock(side_effect=[TimeoutError("private"), OperationCancelledError("stop")])
    stages = ResearchStages("shoulder", "", "", llm, PipelineTraceEmitter(None), diagnostics)
    assert stages.plan_queries([]).used_fallback
    with pytest.raises(OperationCancelledError):
        stages.plan_queries([])
    assert stages.warnings == ["Query planning failed (TimeoutError); used deterministic fallback."]
    assert diagnostics.llm_calls == diagnostics.total_tokens == 0
