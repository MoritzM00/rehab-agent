"""Patient-agnostic Topic Knowledge Base stored as local Markdown with verified PubMed/DOI links."""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from rehab_agent.storage.kb.format import (
    DEFAULT_REVIEW_AFTER_DAYS,
    HIGH_EVIDENCE_TIERS,
    MAX_RECOMMENDED_BODY_CHARS,
    MAX_REVIEW_AFTER_DAYS,
    classify_evidence_tier,
    evaluate_freshness,
    format_verified_sources,
    format_verified_videos,
    parse_frontmatter,
    render_kb_markdown,
    resolve_confined_kb_path,
    slugify_topic,
    strip_existing_verified_sources_section,
)
from rehab_agent.storage.models import (
    KBSaveResult,
    KBTopicDetail,
    KBTopicListItem,
    KBTopicRow,
    KBTopicSummary,
    KnowledgeSearchHit,
)
from rehab_agent.storage.repos import kb as kb_repo
from rehab_agent.storage.repos import paper as paper_repo
from rehab_agent.utils.fs import (
    PRIVATE_FILE_MODE,
    ensure_private_dir,
    write_private_file_atomic,
)
from rehab_agent.utils.identifiers import extract_citations_from_text

if TYPE_CHECKING:
    from rehab_agent.storage.db import RehabDatabase

__all__ = [
    "DEFAULT_REVIEW_AFTER_DAYS",
    "HIGH_EVIDENCE_TIERS",
    "MAX_RECOMMENDED_BODY_CHARS",
    "MAX_REVIEW_AFTER_DAYS",
    "TopicKnowledgeBase",
    "classify_evidence_tier",
    "evaluate_freshness",
    "parse_frontmatter",
    "render_kb_markdown",
    "slugify_topic",
]


def _write_private_bytes_atomic(
    target: Path, content: bytes, *, prefix: str = ".kb-restore-"
) -> None:
    ensure_private_dir(target.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        tmp_path.chmod(PRIVATE_FILE_MODE)
        tmp_path.replace(target)
        target.chmod(PRIVATE_FILE_MODE)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


class TopicKnowledgeBase:
    """Manages patient-agnostic injury/topic Markdown KBs backed by verified SQLite caches."""

    def __init__(self, db: RehabDatabase, kb_dir: Path) -> None:
        self.db = db
        self.kb_dir = Path(kb_dir)

    def _safe_kb_path(self, slug: str) -> Path:
        base = ensure_private_dir(self.kb_dir).resolve()
        candidate = base / f"{slug}.md"
        if candidate.is_symlink():
            raise ValueError(f"Invalid KB path '{slug}.md': refusing to overwrite symlink.")
        target = candidate.resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"Invalid KB slug '{slug}': path escapes KB directory.")
        return target

    def _read_confined_file(
        self,
        slug: str,
        stored_file_path: str,
        *,
        ignore_read_errors: bool = True,
    ) -> tuple[Path | None, str | None]:
        """Resolve and read a KB file strictly inside kb_dir, handling I/O and encoding errors."""
        resolved = resolve_confined_kb_path(self.kb_dir, slug, stored_file_path)
        if resolved is None:
            return None, None
        try:
            return resolved, resolved.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None, None
        except (OSError, UnicodeDecodeError):
            if ignore_read_errors:
                return resolved, None
            raise

    def save_topic(
        self,
        *,
        topic: str,
        body_md: str,
        cited_sources: list[str],
        slug: str | None = None,
        review_after_days: int = DEFAULT_REVIEW_AFTER_DAYS,
        now: datetime | None = None,
    ) -> KBSaveResult:
        """Create or update a Topic KB Markdown file after strictly verifying every cited source."""
        clean_topic = topic.strip()
        if not clean_topic:
            raise ValueError("Topic title cannot be empty.")

        clean_body = body_md.strip()
        if not clean_body:
            raise ValueError("Knowledge base body_md cannot be empty.")

        stripped_body = strip_existing_verified_sources_section(clean_body)
        if not stripped_body:
            raise ValueError(
                "Knowledge base body_md cannot be empty after stripping the Verified Sources section."
            )

        if isinstance(review_after_days, bool) or not (
            1 <= review_after_days <= MAX_REVIEW_AFTER_DAYS
        ):
            raise ValueError(
                f"review_after_days must be between 1 and {MAX_REVIEW_AFTER_DAYS} "
                f"(got {review_after_days})."
            )

        raw_sources = [s.strip() for s in cited_sources if s and s.strip()]
        if not raw_sources:
            raise ValueError(
                "A Topic Knowledge Base entry requires at least one verified PMID or DOI "
                "(or a cached video from a configured trusted YouTube channel) in cited_sources. "
                "Call search_pubmed, fetch_paper_details, search_youtube, or get_youtube_video first."
            )

        clean_slug = slugify_topic(slug if slug and slug.strip() else clean_topic)
        target_path = self._safe_kb_path(clean_slug)
        inline_citations = extract_citations_from_text(
            stripped_body, include_youtube=True, include_pmcid=True
        )
        verified_date_str = (now or datetime.now(UTC)).date().isoformat()

        existed_before = False
        previous_bytes: bytes | None = None
        file_written = False

        try:
            with self.db._connect(immediate=True) as conn:
                verified_papers, verified_videos, unverified = (
                    paper_repo.resolve_verified_sources_in_conn(conn, raw_sources)
                )
                if unverified:
                    joined = ", ".join(unverified)
                    raise ValueError(
                        f"Unverified cited_sources (not found in local paper_cache or video_cache): "
                        f"{joined}. Retrieve and verify each source with search_pubmed, "
                        "fetch_paper_details, search_youtube, or get_youtube_video first."
                    )

                if inline_citations:
                    inline_papers, inline_videos, unverified_inline = (
                        paper_repo.resolve_verified_sources_in_conn(conn, inline_citations)
                    )
                    if unverified_inline:
                        joined_inline = ", ".join(unverified_inline)
                        raise ValueError(
                            "Unverified inline citations in body_md (not found in local paper_cache "
                            f"or video_cache): {joined_inline}. Retrieve and verify each source with "
                            "search_pubmed, fetch_paper_details, search_youtube, or get_youtube_video first."
                        )

                    seen_paper_keys = {str(p.get("cache_key", "")) for p in verified_papers}
                    for paper in inline_papers:
                        pkey = str(paper.get("cache_key", ""))
                        if pkey and pkey not in seen_paper_keys:
                            seen_paper_keys.add(pkey)
                            verified_papers.append(paper)

                    seen_video_ids = {v["video_id"] for v in verified_videos}
                    for video in inline_videos:
                        if video["video_id"] not in seen_video_ids:
                            seen_video_ids.add(video["video_id"])
                            verified_videos.append(video)

                if not verified_papers and not any(
                    v["is_trusted_channel"] for v in verified_videos
                ):
                    raise ValueError(
                        "A Topic Knowledge Base entry cannot be grounded solely in untrusted YouTube videos. "
                        "Include at least one verified PubMed/DOI paper or a video from a configured "
                        "trusted YouTube channel."
                    )

                existing_row = conn.execute(
                    "SELECT revision FROM kb_topics WHERE slug = ?",
                    (clean_slug,),
                ).fetchone()
                next_revision = int(existing_row["revision"]) + 1 if existing_row is not None else 1
                evidence_tier = classify_evidence_tier(verified_papers, verified_videos)
                source_keys = [str(paper.get("cache_key", "")) for paper in verified_papers]
                video_ids = [v["video_id"] for v in verified_videos]

                markdown_content = render_kb_markdown(
                    slug=clean_slug,
                    topic=clean_topic,
                    body_md=stripped_body,
                    sources=verified_papers,
                    videos=verified_videos,
                    evidence_tier=evidence_tier,
                    review_after_days=review_after_days,
                    revision=next_revision,
                    last_verified_at=verified_date_str,
                )

                existed_before = target_path.exists()
                if existed_before:
                    previous_bytes = target_path.read_bytes()
                write_private_file_atomic(target_path, markdown_content, prefix=".kb-")
                file_written = True

                saved_meta = kb_repo.upsert_kb_topic_in_conn(
                    conn,
                    slug=clean_slug,
                    topic=clean_topic,
                    file_path=str(target_path),
                    evidence_tier=evidence_tier,
                    review_after_days=review_after_days,
                    last_verified_at=verified_date_str,
                    source_keys=source_keys,
                    video_ids=video_ids,
                    body_text=stripped_body,
                    kb_dir=self.kb_dir,
                )
        except BaseException:
            if file_written:
                try:
                    if existed_before and previous_bytes is not None:
                        _write_private_bytes_atomic(target_path, previous_bytes)
                    else:
                        target_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        freshness = evaluate_freshness(
            last_verified_at=saved_meta["last_verified_at"],
            review_after_days=int(saved_meta["review_after_days"]),
            evidence_tier=saved_meta["evidence_tier"],
            now=now,
        )

        size_warning: str | None = None
        if len(stripped_body) > MAX_RECOMMENDED_BODY_CHARS:
            size_warning = (
                f"KB body is {len(stripped_body)} chars (recommended <= {MAX_RECOMMENDED_BODY_CHARS}). "
                "Consider keeping KB summaries concise to avoid bloating future context."
            )

        return {
            "slug": saved_meta["slug"],
            "topic": saved_meta["topic"],
            "file_path": saved_meta["file_path"],
            "revision": saved_meta["revision"],
            "evidence_tier": saved_meta["evidence_tier"],
            "last_verified_at": saved_meta["last_verified_at"],
            "review_after_days": saved_meta["review_after_days"],
            "source_count": saved_meta["source_count"],
            "verified_sources": format_verified_sources(saved_meta["sources"]),
            "verified_videos": format_verified_videos(saved_meta["videos"]),
            "freshness_warning": freshness["freshness_warning"],
            "size_warning": size_warning,
        }

    def _effective_metadata(self, meta: KBTopicRow, file_content: str | None) -> tuple[str, int]:
        """Honor manual frontmatter edits to last_verified_at / review_after_days on disk."""
        last_verified = str(meta["last_verified_at"])
        review_days = int(meta["review_after_days"])
        if file_content:
            fm = parse_frontmatter(file_content)
            if fm.get("last_verified_at"):
                last_verified = fm["last_verified_at"]
            if fm.get("review_after_days"):
                try:
                    parsed_days = int(fm["review_after_days"])
                    if 1 <= parsed_days <= MAX_REVIEW_AFTER_DAYS:
                        review_days = parsed_days
                except ValueError:
                    pass
        return last_verified, review_days

    def _build_topic_summary(
        self,
        meta: KBTopicRow,
        file_content: str | None,
        *,
        resolved_path: Path | None = None,
        now: datetime | None = None,
    ) -> KBTopicSummary:
        last_verified, review_days = self._effective_metadata(meta, file_content)
        freshness = evaluate_freshness(
            last_verified_at=last_verified,
            review_after_days=review_days,
            evidence_tier=meta["evidence_tier"],
            now=now,
        )
        return {
            "slug": meta["slug"],
            "topic": meta["topic"],
            "file_path": str(resolved_path) if resolved_path is not None else meta["file_path"],
            "revision": int(meta["revision"]),
            "evidence_tier": meta["evidence_tier"],
            "source_count": int(meta["source_count"]),
            "last_verified_at": last_verified,
            "review_after_days": review_days,
            "age_days": freshness["age_days"],
            "is_stale": freshness["is_stale"],
            "is_low_evidence": freshness["is_low_evidence"],
            "freshness_warning": freshness["freshness_warning"],
        }

    def list_topics(self, *, now: datetime | None = None) -> list[KBTopicListItem]:
        """List all stored Topic KBs with live freshness status and evidence tier."""
        results: list[KBTopicListItem] = []
        for meta in self.db.list_kb_topics():
            resolved_path, file_content = self._read_confined_file(meta["slug"], meta["file_path"])
            file_exists = resolved_path is not None and file_content is not None
            summary = self._build_topic_summary(
                meta,
                file_content,
                resolved_path=resolved_path,
                now=now,
            )
            results.append({**summary, "file_exists": file_exists})
        return results

    def read_topic(
        self, slug_or_topic: str, *, now: datetime | None = None
    ) -> KBTopicDetail | None:
        """Read a Topic KB Markdown document along with freshness & evidence-quality signals."""
        try:
            clean_slug = slugify_topic(slug_or_topic)
        except ValueError:
            return None

        meta = self.db.get_kb_topic(clean_slug)
        if meta is None:
            return None

        resolved_path, content_md = self._read_confined_file(
            meta["slug"], meta["file_path"], ignore_read_errors=False
        )
        if resolved_path is None or content_md is None:
            return None

        summary = self._build_topic_summary(
            meta,
            content_md,
            resolved_path=resolved_path,
            now=now,
        )
        return {
            **summary,
            "verified_sources": format_verified_sources(meta["sources"]),
            "verified_videos": format_verified_videos(meta["videos"]),
            "content_md": content_md,
        }

    def reindex(self) -> dict[str, int]:
        """Rebuild the local SQLite FTS5 search index from disk and cached tables."""
        return self.db.rebuild_search_index(kb_dir=self.kb_dir)

    def search(
        self,
        query: str,
        *,
        scope: str = "all",
        limit: int = 8,
        now: datetime | None = None,
    ) -> list[KnowledgeSearchHit]:
        """Search local KBs, exercises, cached videos, and papers, enriching topic freshness."""
        clean_limit = max(1, int(limit))
        fetch_limit = (
            min(clean_limit * 2, 25)
            if scope.strip().lower() in ("all", "topics", "topic", "kb")
            else clean_limit
        )
        hits = self.db.search_knowledge(query, scope=scope, limit=fetch_limit)
        topic_slugs = [
            str(hit["metadata"].get("slug") or hit["entity_id"])
            for hit in hits
            if hit["entity_type"] == "topic"
        ]
        topic_rows = self.db.get_kb_topic_rows(topic_slugs) if topic_slugs else {}

        enriched: list[KnowledgeSearchHit] = []
        for hit in hits:
            if hit["entity_type"] != "topic":
                enriched.append(hit)
                continue
            meta = hit["metadata"]
            slug = str(meta.get("slug") or hit["entity_id"])
            db_topic = topic_rows.get(slug)
            if db_topic is None:
                continue
            resolved_path, file_content = self._read_confined_file(
                db_topic["slug"], db_topic["file_path"], ignore_read_errors=True
            )
            file_exists = resolved_path is not None and file_content is not None
            if not file_exists:
                continue
            last_verified, review_days = self._effective_metadata(db_topic, file_content)
            freshness = evaluate_freshness(
                last_verified_at=last_verified,
                review_after_days=review_days,
                evidence_tier=db_topic["evidence_tier"],
                now=now,
            )
            meta["last_verified_at"] = last_verified
            meta["review_after_days"] = review_days
            meta["is_stale"] = freshness["is_stale"]
            meta["freshness_warning"] = freshness["freshness_warning"]
            meta["file_exists"] = True
            enriched.append(hit)
        return enriched[:clean_limit]
