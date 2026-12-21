"""Stage 1 clinical query expansion, sanitization, deduplication, and parsing."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from rehab_agent.tools.research.pipeline.models import (
    PlannedPubMedQuery,
    PubMedQueryRole,
    QueryPlan,
)

MAX_PUBMED_QUERIES = 2
MAX_QUERY_CHARS = 140
MAX_RELATED_TERMS = 3
MAX_PREFERRED_CHANNELS = 4
DEFAULT_YOUTUBE_CHANNELS: tuple[str, ...] = ("E3 Rehab",)

# Overlapping clinical search terms used strictly for discovery breadth without asserting
# diagnostic equivalence between the supplied condition and related labels.
_RELATED_CONCEPT_GROUPS: tuple[tuple[str, ...], ...] = (
    (
        "shoulder impingement",
        "subacromial pain",
        "rotator cuff tendinopathy",
    ),
    (
        "subacromial impingement",
        "subacromial pain",
        "rotator cuff tendinopathy",
    ),
    (
        "subacromial pain syndrome",
        "shoulder impingement",
        "rotator cuff tendinopathy",
    ),
    (
        "rotator cuff-related shoulder pain",
        "subacromial pain",
        "rotator cuff tendinopathy",
    ),
)

_EMBEDDED_ID_RE = re.compile(
    r"(?:\b(?:pmid|pmcid|doi)\s*[:#]?\s*[^\s)\]]+"
    r"|\b10\.\d{4,9}/[^\s)\]]+"
    r"|\bpmc\d{4,}\b"
    r"|\b\d{7,9}\s*(?:\[(?:pmid|uid|aid)\])?)",
    re.IGNORECASE,
)
_PUBMED_FIELD_TAG_RE = re.compile(r"\[(?:pt|publication type|ti|tiab|mesh|mh)\]", re.IGNORECASE)
_QUESTION_STOPWORDS = frozenset(
    {
        "and",
        "are",
        "for",
        "from",
        "guideline",
        "guidelines",
        "how",
        "recommendations",
        "should",
        "the",
        "what",
        "when",
        "with",
    }
)


def _clean_phrase(raw: str, *, max_chars: int = MAX_QUERY_CHARS) -> str:
    return " ".join(raw.strip().split())[:max_chars].strip()


def sanitize_pubmed_query(raw: str) -> str:
    """Strip embedded IDs/field overrides and normalize whitespace for a PubMed query."""
    cleaned = _EMBEDDED_ID_RE.sub(" ", raw)
    cleaned = _PUBMED_FIELD_TAG_RE.sub(" ", cleaned)
    cleaned = _clean_phrase(cleaned, max_chars=MAX_QUERY_CHARS)
    # Collapse doubled/dangling boolean operators left behind after stripping tokens.
    while True:
        updated = re.sub(
            r"\b(AND|OR|NOT)(?:\s+(?:AND|OR|NOT))+\b", r"\1", cleaned, flags=re.IGNORECASE
        )
        updated = re.sub(r"^(?:AND|OR|NOT)\b\s*", "", updated, flags=re.IGNORECASE)
        updated = re.sub(r"\s*\b(?:AND|OR|NOT)$", "", updated, flags=re.IGNORECASE)
        updated = re.sub(r"\(\s*\)", "", updated)
        updated = _clean_phrase(updated, max_chars=MAX_QUERY_CHARS)
        if updated == cleaned:
            return updated
        cleaned = updated


def query_equivalence_key(query: str) -> str:
    """Compute a normalized equivalence key for deduplicating PubMed queries."""
    lowered = sanitize_pubmed_query(query).lower()
    lowered = re.sub(r'["()]+', " ", lowered)
    lowered = re.sub(r"\s+", " ", lowered).strip()
    if not lowered:
        return ""
    if " or " in lowered and " and " not in lowered and " not " not in lowered:
        clauses = sorted(
            {
                " ".join(sorted(re.findall(r"[a-z0-9]+", part)))
                for part in re.split(r"\s+or\s+", lowered)
                if part.strip()
            }
        )
        return " | ".join(clauses)
    if " and " not in lowered and " or " not in lowered and " not " not in lowered:
        return " ".join(sorted(re.findall(r"[a-z0-9]+", lowered)))
    return lowered


def expand_related_clinical_terms(condition: str) -> list[str]:
    """Return closely related clinical discovery terms without asserting diagnostic equivalence."""
    norm = _clean_phrase(condition, max_chars=100).lower()
    if not norm:
        return []
    related: list[str] = []
    seen: set[str] = {norm}
    for group in _RELATED_CONCEPT_GROUPS:
        if any(term in norm for term in group):
            for term in group:
                key = term.lower()
                if key not in seen and key not in norm:
                    seen.add(key)
                    related.append(term)
                    if len(related) >= MAX_RELATED_TERMS:
                        return related
            return related
    return related


def deduplicate_planned_queries(
    queries: Sequence[PlannedPubMedQuery],
    *,
    max_queries: int = MAX_PUBMED_QUERIES,
) -> list[PlannedPubMedQuery]:
    """Deduplicate equivalent PubMed queries while preserving order and request limits."""
    deduped: list[PlannedPubMedQuery] = []
    seen_keys: set[str] = set()
    for item in queries:
        clean_q = sanitize_pubmed_query(item.query)
        key = query_equivalence_key(clean_q)
        if not clean_q or not key or key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(PlannedPubMedQuery(query=clean_q, role=item.role))
        if len(deduped) >= max_queries:
            break
    return deduped


def _build_guideline_query(condition: str, related_terms: Sequence[str]) -> str:
    terms = [condition, *related_terms[:2]]
    unique_terms: list[str] = []
    seen: set[str] = set()
    for term in terms:
        clean = sanitize_pubmed_query(term).replace('"', "").strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            unique_terms.append(clean)
    if not unique_terms:
        return ""
    if len(unique_terms) == 1:
        return unique_terms[0][:MAX_QUERY_CHARS]
    selected: list[str] = []
    for term in unique_terms:
        quoted = f'"{term}"'
        candidate = " OR ".join([*selected, quoted])
        if len(candidate) <= MAX_QUERY_CHARS:
            selected.append(quoted)
    return " OR ".join(selected) if selected else unique_terms[0][:MAX_QUERY_CHARS]


def _build_question_query(condition: str, clinical_questions: str) -> str:
    clean_cond = sanitize_pubmed_query(condition)
    if clinical_questions.strip():
        cond_tokens = set(re.findall(r"[a-z0-9]+", clean_cond.lower()))
        q_words: list[str] = []
        for word in re.findall(r"[A-Za-z0-9-]+", clinical_questions):
            low = word.lower()
            if len(low) <= 2 or low in _QUESTION_STOPWORDS or low in cond_tokens:
                continue
            if low not in {w.lower() for w in q_words}:
                q_words.append(low)
            if len(q_words) >= 3:
                break
        if q_words:
            return sanitize_pubmed_query(f"{clean_cond} {' '.join(q_words)}")
    return sanitize_pubmed_query(f"{clean_cond} exercise rehabilitation")


def default_query_plan(topic: str, *, clinical_questions: str = "") -> QueryPlan:
    """Deterministic fallback query plan reserving one guideline search and one question search."""
    condition = sanitize_pubmed_query(topic) or _clean_phrase(topic, max_chars=80)
    related_terms = expand_related_clinical_terms(condition)
    guideline_q = _build_guideline_query(condition, related_terms)
    question_q = _build_question_query(condition, clinical_questions)

    candidates: list[PlannedPubMedQuery] = []
    if guideline_q:
        candidates.append(PlannedPubMedQuery(query=guideline_q, role="guideline"))
    if question_q:
        candidates.append(PlannedPubMedQuery(query=question_q, role="question"))
    planned = deduplicate_planned_queries(candidates, max_queries=MAX_PUBMED_QUERIES)
    if not planned and condition:
        planned = [PlannedPubMedQuery(query=condition, role="question")]

    return QueryPlan(
        pubmed_queries=[p.query for p in planned],
        youtube_query=_clean_phrase(f"{condition} rehab", max_chars=80),
        preferred_youtube_channels=list(DEFAULT_YOUTUBE_CHANNELS),
        used_fallback=True,
        supplied_condition=condition,
        related_terms=related_terms,
        planned_pubmed_queries=planned,
    )


def parse_query_plan(
    raw_text: str,
    *,
    topic: str,
    clinical_questions: str = "",
    extract_json: Callable[[str], dict[str, object] | None],
) -> QueryPlan:
    """Parse and clamp Stage 1 LLM output, falling back deterministically on failure."""
    fallback = default_query_plan(topic, clinical_questions=clinical_questions)
    data = extract_json(raw_text)
    if data is None:
        return fallback

    raw_cond = data.get("supplied_condition")
    supplied_condition = (
        sanitize_pubmed_query(raw_cond) if isinstance(raw_cond, str) else ""
    ) or fallback.supplied_condition

    raw_related = data.get("related_terms")
    related_terms: list[str] = []
    seen_rel: set[str] = {supplied_condition.lower()} if supplied_condition else set()
    if isinstance(raw_related, list):
        for item in raw_related:
            if not isinstance(item, str):
                continue
            clean_rel = sanitize_pubmed_query(item)
            if clean_rel and clean_rel.lower() not in seen_rel:
                seen_rel.add(clean_rel.lower())
                related_terms.append(clean_rel)
            if len(related_terms) >= MAX_RELATED_TERMS:
                break
    elif fallback.related_terms:
        related_terms = list(fallback.related_terms)

    planned: list[PlannedPubMedQuery] = []
    raw_guideline = data.get("guideline_query")
    raw_question = data.get("question_query")
    has_structured = isinstance(raw_guideline, str) or isinstance(raw_question, str)

    if has_structured:
        if isinstance(raw_guideline, str) and raw_guideline.strip():
            planned.append(PlannedPubMedQuery(query=raw_guideline, role="guideline"))
        if isinstance(raw_question, str) and raw_question.strip():
            planned.append(PlannedPubMedQuery(query=raw_question, role="question"))
        planned = deduplicate_planned_queries(planned, max_queries=MAX_PUBMED_QUERIES)
    else:
        raw_queries = data.get("pubmed_queries")
        if isinstance(raw_queries, list):
            legacy_items: list[PlannedPubMedQuery] = []
            for item in raw_queries:
                if isinstance(item, str) and item.strip():
                    role: PubMedQueryRole = "question"
                    legacy_items.append(PlannedPubMedQuery(query=item, role=role))
            planned = deduplicate_planned_queries(legacy_items, max_queries=MAX_PUBMED_QUERIES)

    if not planned:
        return fallback

    raw_yt = data.get("youtube_query")
    youtube_query = (
        _clean_phrase(raw_yt, max_chars=80)
        if isinstance(raw_yt, str) and raw_yt.strip()
        else fallback.youtube_query
    )

    raw_channels = data.get("preferred_youtube_channels")
    channels: list[str] = []
    seen_ch: set[str] = set()
    if isinstance(raw_channels, list):
        for ch in raw_channels:
            if not isinstance(ch, str):
                continue
            clean_ch = ch.strip()
            if clean_ch and clean_ch.lower() not in seen_ch:
                seen_ch.add(clean_ch.lower())
                channels.append(clean_ch)
            if len(channels) >= MAX_PREFERRED_CHANNELS:
                break
    if not channels:
        channels = list(DEFAULT_YOUTUBE_CHANNELS)

    return QueryPlan(
        pubmed_queries=[p.query for p in planned],
        youtube_query=youtube_query,
        preferred_youtube_channels=channels,
        used_fallback=False,
        supplied_condition=supplied_condition,
        related_terms=related_terms,
        planned_pubmed_queries=planned,
    )
