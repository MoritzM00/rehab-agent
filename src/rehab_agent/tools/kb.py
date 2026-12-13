"""Strands tools for reading and writing patient-agnostic Topic Knowledge Base Markdown files."""

from __future__ import annotations

import json
from typing import Any

from strands import tool

from rehab_agent.storage.kb import DEFAULT_REVIEW_AFTER_DAYS, TopicKnowledgeBase


def create_kb_tools(kb: TopicKnowledgeBase) -> list[Any]:
    """Build Strands @tool functions bound to the given local TopicKnowledgeBase."""

    @tool
    def list_topic_kbs() -> str:
        """List saved injury/diagnosis Topic Knowledge Bases with freshness status and evidence tier.

        Use this to quickly see which clinical topics already have curated, verified local notes
        before deciding whether to read a KB or search PubMed.

        Returns:
            JSON list of topic summaries (slug, topic, evidence_tier, source_count, is_stale, freshness_warning).
        """
        topics = kb.list_topics()
        if not topics:
            return json.dumps(
                {
                    "status": "empty",
                    "message": "No Topic Knowledge Bases saved yet.",
                    "topics": [],
                },
                indent=2,
            )
        return json.dumps({"status": "ok", "topics": topics}, indent=2)

    @tool
    def read_topic_kb(slug: str) -> str:
        """Read a saved patient-agnostic Topic Knowledge Base Markdown file along with freshness checks.

        Check `is_stale` and `freshness_warning` in the response: if stale or lower-evidence,
        run `search_pubmed` to verify current clinical guidelines before relying on it.

        Args:
            slug: Topic slug or name (e.g., "shoulder-impingement" or "Supraspinatus Tendinopathy").

        Returns:
            JSON object containing the Markdown document, verified source links, and freshness warnings.
        """
        entry = kb.read_topic(slug)
        if entry is None:
            return json.dumps(
                {
                    "status": "not_found",
                    "error": f"No Topic Knowledge Base found for '{slug}'.",
                },
                indent=2,
            )
        return json.dumps({"status": "ok", "kb": entry}, indent=2)

    @tool
    def save_topic_kb(
        topic: str,
        body_md: str,
        cited_sources: list[str],
        slug: str | None = None,
        review_after_days: int = DEFAULT_REVIEW_AFTER_DAYS,
    ) -> str:
        """Create or update a concise, patient-agnostic Topic Knowledge Base Markdown file.

        Strictly requires at least one verified PMID or DOI already cached via `search_pubmed`
        or `fetch_paper_details`—any unverified or invented citation is rejected. Python automatically
        generates YAML frontmatter and the `## Verified Sources` footer with canonical PubMed/DOI URLs.
        Never include personal user data in a Topic KB.

        Args:
            topic: Clean clinical topic name (e.g., "Subacromial Pain Syndrome (Shoulder Impingement)").
            body_md: Concise, scannable Markdown body (~400-700 words) with inline [PMID:...] citations covering mechanism, load/pain rules, rehab principles/timelines, and red flags.
            cited_sources: Non-empty list of verified PMIDs or DOIs already in local paper_cache.
            slug: Optional stable kebab-case slug (e.g., "shoulder-impingement"). Derived from `topic` if omitted.
            review_after_days: Days before this KB is flagged stale for PubMed re-verification (default 180).

        Returns:
            JSON object with saved KB metadata, file path, revision, evidence tier, and verified sources.
        """
        try:
            saved = kb.save_topic(
                topic=topic,
                body_md=body_md,
                cited_sources=cited_sources,
                slug=slug,
                review_after_days=review_after_days,
            )
            return json.dumps({"status": "saved", "kb": saved}, indent=2)
        except ValueError as exc:
            return json.dumps({"status": "error", "error": str(exc)}, indent=2)

    return [list_topic_kbs, read_topic_kb, save_topic_kb]
