"""Stateless Researcher sub-agent tool and execution guard."""

from __future__ import annotations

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
    "MAX_RESEARCH_TOOL_CALLS",
    "MAX_USER_REFERENCE_LENGTH",
    "ResearchAgentCallable",
    "ResearchAgentFactory",
    "ResearchCancelledError",
    "ResearchGuardHook",
    "ResearchToolList",
    "build_research_prompt",
    "create_research_agent",
    "create_research_tool",
    "merge_verified_sources",
    "merge_verified_videos",
]
