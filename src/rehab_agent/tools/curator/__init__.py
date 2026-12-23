"""Stateless Exercise Card Curator sub-pipeline tool (`prepare_exercise_cards`)."""

from __future__ import annotations

import threading

from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.curator.runner import run_exercise_curator
from rehab_agent.tools.research.pipeline.llm import StageLLMCallable
from rehab_agent.tracing import SimpleTraceHook

__all__ = ["create_curator_tool", "run_exercise_curator"]


def create_curator_tool(
    *,
    settings: Settings,
    db: RehabDatabase,
    parent_trace_hook: SimpleTraceHook | None = None,
    youtube_client: YouTubeClient | None = None,
    stage_llm: StageLLMCallable | None = None,
    cancel_signal: threading.Event | None = None,
    reuse_only: bool = False,
) -> list[DecoratedFunctionTool[..., str]]:
    """Create the `prepare_exercise_cards` sub-pipeline tool for the main Rehab Agent."""

    @tool
    def prepare_exercise_cards(
        exercises: list[dict[str, object] | str],
        body_area: str = "",
        cited_sources: list[str] | None = None,
        clinical_context: str = "",
        include_videos: bool = True,
    ) -> str:
        """Batch-prepare reusable, patient-agnostic Exercise Cards and verified YouTube demo links.

        Use this BEFORE `save_rehab_plan` whenever a plan introduces new exercises (or needs demo
        videos attached). This delegates YouTube demo lookup and Exercise Card creation to a fast
        stateless Curator sub-pipeline so your conversation stays lean:
        - Reuses equivalent cards and reviews new evidence or equipment variants.
        - Concurrently searches cached video chapters and YouTube demos for exercises that need them.
        - Saves patient-agnostic Exercise Cards in SQLite with verified URLs and citations.
        - Returns compact receipts with request_id (r1, r2, ... in input order), slug and verified links ready
          to reference in `save_rehab_plan(phases=...)`.

        Never include personal user details or patient-specific sets/reps/loads in inputs.

        Args:
            exercises: List of exercise names (strings) or dicts with keys `name` (required),
                optional `slug`, `body_area`, `equipment`, `notes` (patient-agnostic clinical focus),
                `cited_sources`, and `demo_videos` (verified chapter/video URLs already returned by research).
                Specify required equipment for this variant only. Use its returned slug in plans.
            body_area: Default anatomical region for exercises that omit `body_area` (e.g., "knee", "shoulder").
            cited_sources: Optional list of verified PMIDs/DOIs from `research_topic` or local knowledge to attach where relevant.
            clinical_context: Optional brief patient-agnostic topic context (e.g., "patellar tendinopathy progressive loading").
            include_videos: If True (default), search for verified YouTube demo videos when missing.

        Returns:
            Compact JSON receipt with saved/reused Exercise Card slugs and verified demo links.
        """
        return run_exercise_curator(
            exercises=exercises,
            body_area=body_area,
            cited_sources=cited_sources,
            clinical_context=clinical_context,
            include_videos=include_videos,
            settings=settings,
            db=db,
            youtube_client=youtube_client,
            stage_llm=stage_llm,
            parent_trace_hook=parent_trace_hook,
            cancel_signal=cancel_signal,
            reuse_only=reuse_only,
        )

    return [prepare_exercise_cards]
