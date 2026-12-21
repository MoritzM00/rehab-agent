"""Strands tools for reading and writing patient-agnostic Topic Knowledge Base Markdown files."""

from __future__ import annotations

from datetime import datetime

from strands import tool
from strands.tools.decorator import DecoratedFunctionTool

from rehab_agent.storage.kb import DEFAULT_REVIEW_AFTER_DAYS, TopicKnowledgeBase
from rehab_agent.tools.responses import tool_error, tool_json


def create_kb_tools(
    kb: TopicKnowledgeBase,
    *,
    read_only: bool = False,
    now: datetime | None = None,
) -> list[DecoratedFunctionTool[..., str]]:
    """Build Strands @tool functions bound to the given local TopicKnowledgeBase."""

    @tool
    def search_local_knowledge(
        query: str,
        scope: str = "all",
        limit: int = 8,
    ) -> str:
        """Search all local rehab knowledge (Topic KBs, Exercise Cards, cached videos & chapters, cached papers).

        Call this BEFORE querying external APIs (`search_pubmed` or `search_youtube`) to reuse
        existing evidence syntheses, vetted exercise cards, chapter timestamps, and cached abstracts.

        Args:
            query: Clinical keywords, condition name, or exercise name (e.g., "side lying external rotation", "subacromial tendon load").
            scope: Restrict results to "all", "topics", "exercises", "videos", or "papers" (default "all").
            limit: Maximum number of ranked hits to return (clamped between 1 and 25, default 8).

        Returns:
            JSON list of BM25-ranked local hits with entity type, ID/slug, snippet, and key metadata.
        """
        try:
            hits = kb.search(query, scope=scope, limit=limit, now=now)
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            return tool_error(str(exc))

        if not hits:
            return tool_json(
                "empty",
                query=query,
                scope=scope,
                message="No matching local knowledge found.",
                hits=[],
            )
        return tool_json("ok", query=query, scope=scope, count=len(hits), hits=hits)

    @tool
    def list_topic_kbs() -> str:
        """List saved injury/diagnosis Topic Knowledge Bases with freshness status and evidence tier.

        Use this to quickly see which clinical topics already have curated, verified local notes
        before deciding whether to read a KB or search PubMed.

        Returns:
            JSON list of topic summaries (slug, topic, evidence_tier, source_count, is_stale, freshness_warning).
        """
        try:
            topics = kb.list_topics(now=now)
        except (OSError, UnicodeDecodeError) as exc:
            return tool_error(f"Failed to read Topic Knowledge Bases: {exc}")
        if not topics:
            return tool_json(
                "empty",
                message="No Topic Knowledge Bases saved yet.",
                topics=[],
            )
        return tool_json("ok", topics=topics)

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
        try:
            entry = kb.read_topic(slug, now=now)
        except (OSError, UnicodeDecodeError) as exc:
            return tool_error(f"Failed to read Topic Knowledge Base '{slug}': {exc}")
        if entry is None:
            return tool_json("not_found", error=f"No Topic Knowledge Base found for '{slug}'.")
        return tool_json("ok", kb=entry)

    @tool
    def save_topic_kb(
        topic: str,
        body_md: str,
        cited_sources: list[str],
        slug: str | None = None,
        review_after_days: int = DEFAULT_REVIEW_AFTER_DAYS,
    ) -> str:
        """Create or update a concise, patient-agnostic Topic Knowledge Base Markdown file.

        Strictly requires at least one verified PMID/DOI (cached via `search_pubmed` or
        `fetch_paper_details`) or a verified YouTube video from a configured trusted channel
        (cached via `search_youtube` or `get_youtube_video`). Any unverified or invented
        citation is rejected. Python automatically generates YAML frontmatter and the
        `## Verified Sources` footer with canonical PubMed/DOI and YouTube URLs.
        Never include personal user data in a Topic KB.

        Args:
            topic: Clean clinical topic name (e.g., "Subacromial Pain Syndrome (Shoulder Impingement)").
            body_md: Concise, scannable Markdown body (~400-700 words) with inline [PMID:...] and/or [YT:...] citations covering mechanism, load/pain rules, rehab principles/timelines, and red flags.
            cited_sources: Non-empty list of verified PMIDs, DOIs, or YouTube citations/URLs (e.g., ["PMID:32456789", "YT:abc12345678"]) already in local cache.
            slug: Optional stable kebab-case slug (e.g., "shoulder-impingement"). Derived from `topic` if omitted.
            review_after_days: Days before this KB is flagged stale for re-verification (default 180).

        Returns:
            JSON object with saved KB metadata, file path, revision, evidence tier, and verified sources/videos.
        """
        try:
            saved = kb.save_topic(
                topic=topic,
                body_md=body_md,
                cited_sources=cited_sources,
                slug=slug,
                review_after_days=review_after_days,
            )
            return tool_json("saved", kb=saved)
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            return tool_error(str(exc))

    if read_only:
        return [search_local_knowledge, list_topic_kbs, read_topic_kb]
    return [search_local_knowledge, list_topic_kbs, read_topic_kb, save_topic_kb]
