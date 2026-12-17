"""Deterministic 5-stage clinical research pipeline subpackage."""

from __future__ import annotations

from rehab_agent.tools.research.pipeline.llm import (
    PipelineStageName,
    PipelineTraceEmitter,
    StageLLMCallable,
    StageLLMResponse,
    StageUsage,
    create_gemini_stage_llm,
)
from rehab_agent.tools.research.pipeline.models import (
    MAX_USER_REFERENCE_LENGTH,
    CandidatePaper,
    CandidateVideo,
    ExtractedPaper,
    ExtractedVideo,
    ExtractionStageResult,
    QueryPlan,
    SearchStageResult,
    SynthesisOutput,
    TriageSelection,
    split_user_references,
    validate_user_reference,
)
from rehab_agent.tools.research.pipeline.runner import run_research_pipeline

__all__ = [
    "MAX_USER_REFERENCE_LENGTH",
    "CandidatePaper",
    "CandidateVideo",
    "ExtractedPaper",
    "ExtractedVideo",
    "ExtractionStageResult",
    "PipelineStageName",
    "PipelineTraceEmitter",
    "QueryPlan",
    "SearchStageResult",
    "StageLLMCallable",
    "StageLLMResponse",
    "StageUsage",
    "SynthesisOutput",
    "TriageSelection",
    "create_gemini_stage_llm",
    "run_research_pipeline",
    "split_user_references",
    "validate_user_reference",
]
