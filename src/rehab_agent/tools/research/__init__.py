"""Stateless Researcher sub-agent tool, source extractor, and execution guard."""

from __future__ import annotations

from rehab_agent.tools.extractor import (
    EXTRACTOR_SYSTEM_PROMPT,
    FALLBACK_RAW_CHARS,
    MAX_EXTRACT_PAPER_CHARS,
    MAX_EXTRACT_TRANSCRIPT_CHARS,
    MIN_EXTRACT_PAPER_CHARS,
    MIN_EXTRACT_TRANSCRIPT_CHARS,
    ExtractorAgentCallable,
    ExtractorAgentFactory,
    SourceExtractor,
    SourceKind,
    build_extraction_prompt,
    create_extractor_agent,
    create_source_extractor,
)
from rehab_agent.tools.research.agent import (
    MAX_USER_REFERENCE_LENGTH,
    ResearchAgentCallable,
    ResearchAgentFactory,
    ResearchToolList,
    build_research_prompt,
    create_research_agent,
    create_research_tool,
)
from rehab_agent.tools.research.guard import (
    MAX_RESEARCH_TOOL_CALLS,
    ResearchCancelledError,
    ResearchGuardHook,
    merge_verified_sources,
    merge_verified_videos,
)

__all__ = [
    "EXTRACTOR_SYSTEM_PROMPT",
    "FALLBACK_RAW_CHARS",
    "MAX_EXTRACT_PAPER_CHARS",
    "MAX_EXTRACT_TRANSCRIPT_CHARS",
    "MAX_RESEARCH_TOOL_CALLS",
    "MAX_USER_REFERENCE_LENGTH",
    "MIN_EXTRACT_PAPER_CHARS",
    "MIN_EXTRACT_TRANSCRIPT_CHARS",
    "ExtractorAgentCallable",
    "ExtractorAgentFactory",
    "ResearchAgentCallable",
    "ResearchAgentFactory",
    "ResearchCancelledError",
    "ResearchGuardHook",
    "ResearchToolList",
    "SourceExtractor",
    "SourceKind",
    "build_extraction_prompt",
    "build_research_prompt",
    "create_extractor_agent",
    "create_research_agent",
    "create_research_tool",
    "create_source_extractor",
    "merge_verified_sources",
    "merge_verified_videos",
]
