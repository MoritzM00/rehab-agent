"""Patient-agnostic Topic Knowledge Base stored as local Markdown with verified PubMed/DOI links."""

from __future__ import annotations

import os
import re
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from rehab_agent.db import RehabDatabase
from rehab_agent.identifiers import format_canonical_citation

DEFAULT_REVIEW_AFTER_DAYS = 180
MAX_RECOMMENDED_BODY_CHARS = 5000

HIGH_EVIDENCE_TIERS = frozenset(
    {
        "clinical_practice_guideline",
        "systematic_review_or_meta_analysis",
    }
)

_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")
_VERIFIED_SOURCES_HEADING_RE = re.compile(
    r"(?im)^\s*#{1,3}\s+verified\s+sources\b.*$",
)
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def slugify_topic(raw: str) -> str:
    """Convert a topic name or candidate slug into a safe lowercase kebab-case filename stem."""
    cleaned = _NON_SLUG_RE.sub("-", raw.strip().lower()).strip("-")
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip("-")
    if not cleaned:
        raise ValueError(f"Could not derive a valid topic slug from '{raw}'.")
    return cleaned


def classify_evidence_tier(papers: list[dict[str, Any]]) -> str:
    """Compute the highest evidence tier represented by a list of cached papers."""
    all_types = " ".join((p.get("pub_types") or "").lower() for p in papers)
    if "practice guideline" in all_types or "guideline" in all_types:
        return "clinical_practice_guideline"
    if "meta-analysis" in all_types or "systematic review" in all_types:
        return "systematic_review_or_meta_analysis"
    if (
        "randomized controlled trial" in all_types
        or "clinical trial" in all_types
        or "review" in all_types
    ):
        return "clinical_study_or_review"
    return "general_literature"


def _parse_iso_date(raw: str) -> date | None:
    text = raw.strip().strip('"').strip("'")
    if not text:
        return None
    try:
        if "T" in text:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def parse_frontmatter(markdown_text: str) -> dict[str, str]:
    """Parse simple key: value YAML frontmatter lines from a KB Markdown file."""
    match = _FRONTMATTER_RE.match(markdown_text)
    if not match:
        return {}
    result: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        k = key.strip()
        v = value.strip().strip('"').strip("'")
        if k:
            result[k] = v
    return result


def evaluate_freshness(
    *,
    last_verified_at: str,
    review_after_days: int,
    evidence_tier: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute age, staleness, and evidence-quality warnings for a topic KB."""
    today = (now or datetime.now(UTC)).date()
    verified_date = _parse_iso_date(last_verified_at)
    if verified_date is None:
        age_days: int | None = None
        is_stale = True
    else:
        age_days = max(0, (today - verified_date).days)
        is_stale = age_days > max(1, int(review_after_days))

    is_low_evidence = evidence_tier not in HIGH_EVIDENCE_TIERS
    warnings: list[str] = []
    if is_stale:
        if age_days is None:
            warnings.append(
                "STALE: last_verified_at date is missing or unreadable. "
                "Run search_pubmed to verify current guidelines before relying on this KB."
            )
        else:
            warnings.append(
                f"STALE: last verified {age_days} days ago (limit {review_after_days} days). "
                "Run search_pubmed to check for newer clinical guidelines before relying on this KB."
            )
    if is_low_evidence:
        warnings.append(
            f"LOWER EVIDENCE TIER ({evidence_tier}): no clinical practice guideline, "
            "systematic review, or meta-analysis is linked yet. Consider checking PubMed for higher-tier reviews."
        )

    return {
        "age_days": age_days,
        "is_stale": is_stale,
        "is_low_evidence": is_low_evidence,
        "freshness_warning": " ".join(warnings) if warnings else None,
    }


def _strip_existing_verified_sources_section(body_md: str) -> str:
    """Strip any LLM-written '## Verified Sources' footer so Python owns it deterministically."""
    lines = body_md.strip().splitlines()
    for idx, line in enumerate(lines):
        if _VERIFIED_SOURCES_HEADING_RE.match(line):
            return "\n".join(lines[:idx]).rstrip()
    return body_md.strip()


def _yaml_escape(value: str) -> str:
    """Safely quote a YAML scalar if it contains special characters."""
    clean = value.replace("\n", " ").strip()
    if any(ch in clean for ch in (":", "#", '"', "'", "[", "]", "{", "}", ",")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def render_kb_markdown(
    *,
    slug: str,
    topic: str,
    body_md: str,
    sources: list[dict[str, Any]],
    evidence_tier: str,
    review_after_days: int,
    revision: int,
    last_verified_at: str,
) -> str:
    """Render a deterministic Topic KB Markdown document with frontmatter and verified links."""
    clean_body = _strip_existing_verified_sources_section(body_md)
    if not clean_body.startswith("# "):
        clean_body = f"# {topic.strip()}\n\n{clean_body}"

    frontmatter = "\n".join(
        [
            "---",
            f"slug: {_yaml_escape(slug)}",
            f"topic: {_yaml_escape(topic.strip())}",
            f"last_verified_at: {last_verified_at}",
            f"review_after_days: {int(review_after_days)}",
            f"evidence_tier: {evidence_tier}",
            f"source_count: {len(sources)}",
            f"revision: {int(revision)}",
            "---",
        ]
    )

    source_lines = ["## Verified Sources", ""]
    for src in sources:
        title = (src.get("title") or "Untitled Article").strip()
        url = (src.get("url") or "").strip()
        if not url:
            if src.get("pmid"):
                url = f"https://pubmed.ncbi.nlm.nih.gov/{src['pmid']}/"
            elif src.get("doi"):
                url = f"https://doi.org/{src['doi']}"

        id_tags: list[str] = []
        if src.get("pmid"):
            id_tags.append(f"`PMID:{src['pmid']}`")
        if src.get("doi"):
            id_tags.append(f"`DOI:{src['doi']}`")
        ids_display = " / ".join(id_tags)

        meta_parts: list[str] = []
        if src.get("authors"):
            meta_parts.append(str(src["authors"]).strip())
        if src.get("journal"):
            meta_parts.append(f"*{str(src['journal']).strip()}*")
        if src.get("pub_year"):
            meta_parts.append(str(src["pub_year"]).strip())
        meta_str = ", ".join(meta_parts)

        pub_types = str(src.get("pub_types") or "").strip()
        title_link = f"**[{title}]({url})**" if url else f"**{title}**"

        bullet = f"- {title_link}"
        if meta_str:
            bullet += f" ({meta_str})"
        if ids_display:
            bullet += f" — {ids_display}"
        if pub_types:
            bullet += f" · *{pub_types}*"
        source_lines.append(bullet)

    return f"{frontmatter}\n\n{clean_body}\n\n" + "\n".join(source_lines) + "\n"


class TopicKnowledgeBase:
    """Manages patient-agnostic injury/topic Markdown KBs backed by verified SQLite paper_cache."""

    def __init__(self, db: RehabDatabase, kb_dir: Path) -> None:
        self.db = db
        self.kb_dir = Path(kb_dir)

    def _ensure_kb_dir(self) -> Path:
        self.kb_dir.mkdir(parents=True, exist_ok=True)
        self.kb_dir.chmod(0o700)
        return self.kb_dir.resolve()

    def _safe_kb_path(self, slug: str) -> Path:
        base = self._ensure_kb_dir()
        target = (base / f"{slug}.md").resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"Invalid KB slug '{slug}': path escapes KB directory.")
        return target

    def _write_file_atomic(self, target: Path, content: str) -> None:
        """Write Markdown atomically with owner-only permissions (0600)."""
        self._ensure_kb_dir()
        fd, tmp_name = tempfile.mkstemp(prefix=".kb-", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            tmp_path.chmod(0o600)
            tmp_path.replace(target)
            target.chmod(0o600)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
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
    ) -> dict[str, Any]:
        """Create or update a Topic KB Markdown file after strictly verifying every cited source."""
        clean_topic = topic.strip()
        if not clean_topic:
            raise ValueError("Topic title cannot be empty.")

        clean_body = body_md.strip()
        if not clean_body:
            raise ValueError("Knowledge base body_md cannot be empty.")

        if review_after_days < 1:
            raise ValueError(f"review_after_days must be >= 1 (got {review_after_days}).")

        raw_sources = [s.strip() for s in cited_sources if s and s.strip()]
        if not raw_sources:
            raise ValueError(
                "A Topic Knowledge Base entry requires at least one verified PMID or DOI in cited_sources. "
                "Call search_pubmed or fetch_paper_details first."
            )

        verified_papers, unverified = self.db.resolve_verified_papers(raw_sources)
        if unverified:
            joined = ", ".join(unverified)
            raise ValueError(
                f"Unverified cited_sources (not found in local paper_cache): {joined}. "
                "Retrieve and verify each source with search_pubmed or fetch_paper_details first."
            )

        clean_slug = slugify_topic(slug if slug and slug.strip() else clean_topic)
        target_path = self._safe_kb_path(clean_slug)

        existing = self.db.get_kb_topic(clean_slug)
        next_revision = int(existing["revision"]) + 1 if existing is not None else 1
        verified_date_str = (now or datetime.now(UTC)).date().isoformat()
        evidence_tier = classify_evidence_tier(verified_papers)
        source_keys = [str(paper["cache_key"]) for paper in verified_papers]

        markdown_content = render_kb_markdown(
            slug=clean_slug,
            topic=clean_topic,
            body_md=clean_body,
            sources=verified_papers,
            evidence_tier=evidence_tier,
            review_after_days=review_after_days,
            revision=next_revision,
            last_verified_at=verified_date_str,
        )
        self._write_file_atomic(target_path, markdown_content)

        saved_meta = self.db.upsert_kb_topic(
            slug=clean_slug,
            topic=clean_topic,
            file_path=str(target_path),
            evidence_tier=evidence_tier,
            review_after_days=review_after_days,
            last_verified_at=verified_date_str,
            source_keys=source_keys,
        )
        freshness = evaluate_freshness(
            last_verified_at=saved_meta["last_verified_at"],
            review_after_days=int(saved_meta["review_after_days"]),
            evidence_tier=saved_meta["evidence_tier"],
            now=now,
        )

        size_warning: str | None = None
        if len(clean_body) > MAX_RECOMMENDED_BODY_CHARS:
            size_warning = (
                f"KB body is {len(clean_body)} chars (recommended <= {MAX_RECOMMENDED_BODY_CHARS}). "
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
            "verified_sources": [
                {
                    "citation": format_canonical_citation(s.get("pmid"), s.get("doi")),
                    "title": s.get("title", ""),
                    "pub_year": s.get("pub_year", ""),
                    "pub_types": s.get("pub_types", ""),
                    "url": s.get("url", ""),
                }
                for s in saved_meta["sources"]
            ],
            "freshness_warning": freshness["freshness_warning"],
            "size_warning": size_warning,
        }

    def _effective_metadata(
        self, meta: dict[str, Any], file_content: str | None
    ) -> tuple[str, int]:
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
                    if parsed_days >= 1:
                        review_days = parsed_days
                except ValueError:
                    pass
        return last_verified, review_days

    def list_topics(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """List all stored Topic KBs with live freshness status and evidence tier."""
        topics = self.db.list_kb_topics()
        results: list[dict[str, Any]] = []
        for meta in topics:
            file_path = Path(meta["file_path"])
            file_exists = file_path.is_file()
            file_content = file_path.read_text(encoding="utf-8") if file_exists else None
            last_verified, review_days = self._effective_metadata(meta, file_content)
            freshness = evaluate_freshness(
                last_verified_at=last_verified,
                review_after_days=review_days,
                evidence_tier=meta["evidence_tier"],
                now=now,
            )
            results.append(
                {
                    "slug": meta["slug"],
                    "topic": meta["topic"],
                    "file_path": meta["file_path"],
                    "file_exists": file_exists,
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
            )
        return results

    def read_topic(
        self, slug_or_topic: str, *, now: datetime | None = None
    ) -> dict[str, Any] | None:
        """Read a Topic KB Markdown document along with freshness & evidence-quality signals."""
        try:
            clean_slug = slugify_topic(slug_or_topic)
        except ValueError:
            return None

        meta = self.db.get_kb_topic(clean_slug)
        if meta is None:
            return None

        file_path = Path(meta["file_path"])
        if not file_path.is_file():
            return None

        content_md = file_path.read_text(encoding="utf-8")
        last_verified, review_days = self._effective_metadata(meta, content_md)
        freshness = evaluate_freshness(
            last_verified_at=last_verified,
            review_after_days=review_days,
            evidence_tier=meta["evidence_tier"],
            now=now,
        )

        return {
            "slug": meta["slug"],
            "topic": meta["topic"],
            "file_path": meta["file_path"],
            "revision": int(meta["revision"]),
            "evidence_tier": meta["evidence_tier"],
            "last_verified_at": last_verified,
            "review_after_days": review_days,
            "age_days": freshness["age_days"],
            "is_stale": freshness["is_stale"],
            "is_low_evidence": freshness["is_low_evidence"],
            "freshness_warning": freshness["freshness_warning"],
            "source_count": meta["source_count"],
            "verified_sources": [
                {
                    "citation": format_canonical_citation(s.get("pmid"), s.get("doi")),
                    "title": s.get("title", ""),
                    "pub_year": s.get("pub_year", ""),
                    "pub_types": s.get("pub_types", ""),
                    "url": s.get("url", ""),
                }
                for s in meta["sources"]
            ],
            "content_md": content_md,
        }
