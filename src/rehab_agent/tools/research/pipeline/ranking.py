"""Deterministic pre-triage relevance and evidence ranking for candidate papers."""

from __future__ import annotations

import re
from collections.abc import Sequence

from rehab_agent.tools.research.pipeline.models import CandidatePaper
from rehab_agent.tools.research.pipeline.queries import expand_related_clinical_terms

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_NEGATED_CLAUSE_RE = re.compile(
    r"\b(?:rather than|instead of|not for|excluding|as opposed to)\b[^.;:\n]*",
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "care",
        "clinical",
        "for",
        "from",
        "guideline",
        "guidelines",
        "how",
        "in",
        "into",
        "is",
        "management",
        "of",
        "on",
        "or",
        "patients",
        "practice",
        "recommendations",
        "rehab",
        "rehabilitation",
        "review",
        "should",
        "study",
        "systematic",
        "the",
        "therapy",
        "to",
        "treatment",
        "trial",
        "what",
        "when",
        "with",
    }
)

_BROAD_CONDITION_TOKENS = frozenset(
    {
        "adults",
        "chronic",
        "condition",
        "disorder",
        "injury",
        "pain",
        "syndrome",
    }
)

_SURGICAL_MISMATCH_TERMS = frozenset(
    {
        "arthroplasty",
        "intraoperative",
        "perioperative",
        "postoperative",
        "surgical",
    }
)


def _tokenize(text: str, *, drop_broad_condition: bool = False) -> set[str]:
    tokens = {
        tok for tok in _TOKEN_RE.findall(text.lower()) if len(tok) > 2 and tok not in _STOPWORDS
    }
    if drop_broad_condition:
        tokens -= _BROAD_CONDITION_TOKENS
    return tokens


def _normalize_phrase(text: str) -> str:
    return " ".join(_TOKEN_RE.findall(text.lower()))


def _strip_negated_clauses(text: str) -> str:
    return _NEGATED_CLAUSE_RE.sub(" ", text)


def compute_passage_score(cand: CandidatePaper) -> int:
    """Score usable text availability (full text > substantive abstract > scope-only/missing)."""
    has_retrieved_full_text = bool(
        (cand.preloaded_full_text or "").strip() or str(cand.paper.get("full_text") or "").strip()
    )
    abstract = str(cand.paper.get("abstract") or "").strip()
    has_substantive_abstract = bool(abstract) and cand.abstract_note is None
    if has_retrieved_full_text:
        return 2
    if has_substantive_abstract:
        return 1
    return 0


def _contains_phrase(text_norm: str, phrase: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {text_norm} "


def _score_relevance(
    cand: CandidatePaper,
    *,
    primary_phrases: Sequence[str],
    related_phrases: Sequence[str],
    primary_tokens: set[str],
    question_tokens: set[str],
    query_surgical_terms: set[str],
) -> tuple[int, int]:
    """Compute (relevance_tier 0..2, relevance_score 0..6) for population and question fit."""
    if not primary_phrases and not primary_tokens and not question_tokens:
        return (1, 0)

    title_raw = str(cand.paper.get("title") or "")
    abstract_raw = str(cand.paper.get("abstract") or "")
    title_norm = _normalize_phrase(title_raw)
    abstract_pos_text = _strip_negated_clauses(abstract_raw)
    abstract_pos_norm = _normalize_phrase(abstract_pos_text)
    title_tokens = _tokenize(title_raw)
    abstract_pos_tokens = _tokenize(abstract_pos_text)
    combined_tokens = title_tokens | abstract_pos_tokens

    condition_fit = 0
    if any(_contains_phrase(title_norm, phrase) for phrase in primary_phrases):
        condition_fit = 4
    elif any(_contains_phrase(title_norm, phrase) for phrase in related_phrases):
        condition_fit = 3
    elif primary_tokens:
        title_hits = len(primary_tokens & title_tokens)
        if title_hits == len(primary_tokens):
            condition_fit = 4
        elif title_hits > 0:
            condition_fit = 2 if title_hits >= 2 else 1
        elif primary_tokens.issubset(abstract_pos_tokens):
            condition_fit = 2

    if condition_fit < 2 and any(
        _contains_phrase(abstract_pos_norm, phrase)
        for phrase in (*primary_phrases, *related_phrases)
    ):
        condition_fit = max(condition_fit, 2)

    question_hits = len(question_tokens & combined_tokens) if question_tokens else 0
    question_fit = 2 if question_hits >= 2 else (1 if question_hits == 1 else 0)

    # Penalize surgical/arthroplasty populations when the clinical query does not ask for them.
    title_all_tokens = set(_TOKEN_RE.findall(title_raw.lower()))
    abstract_pos_all_tokens = set(_TOKEN_RE.findall(abstract_pos_text.lower()))
    title_is_nonsurgical = any(
        _contains_phrase(title_norm, cue) for cue in ("nonsurgical", "non surgical", "conservative")
    )
    title_has_unrequested_surgical = bool(
        (title_all_tokens & _SURGICAL_MISMATCH_TERMS) - query_surgical_terms
    )
    abstract_has_unrequested_surgical = bool(
        (abstract_pos_all_tokens & _SURGICAL_MISMATCH_TERMS) - query_surgical_terms
    )
    if not title_is_nonsurgical and (
        title_has_unrequested_surgical or (abstract_has_unrequested_surgical and condition_fit < 3)
    ):
        condition_fit = max(0, condition_fit - 2)
        if condition_fit == 0:
            question_fit = 0

    total_score = condition_fit + question_fit
    if condition_fit >= 3 or (condition_fit >= 2 and question_fit >= 2):
        tier = 2
    elif condition_fit >= 1 or question_fit >= 1:
        tier = 1
    else:
        tier = 0
    return (tier, total_score)


def rank_paper_candidates(
    candidates: Sequence[CandidatePaper],
    *,
    topic: str = "",
    clinical_questions: str = "",
    supplied_condition: str = "",
    related_terms: Sequence[str] = (),
) -> list[CandidatePaper]:
    """Rank candidates by population/question fit, evidence tier, recency, passages, and ID."""
    base_condition = supplied_condition.strip() or topic.strip()
    primary_phrases = [
        p for p in {_normalize_phrase(base_condition), _normalize_phrase(topic)} if p
    ]
    expanded_related = list(related_terms)
    if base_condition:
        for term in expand_related_clinical_terms(base_condition):
            if term.lower() not in {r.lower() for r in expanded_related}:
                expanded_related.append(term)
    related_phrases = [
        p
        for p in (_normalize_phrase(t) for t in expanded_related)
        if p and p not in primary_phrases
    ]
    primary_tokens = _tokenize(base_condition, drop_broad_condition=True)
    question_tokens = _tokenize(clinical_questions) - primary_tokens
    query_surgical_terms = (
        set(_TOKEN_RE.findall(f"{base_condition} {topic} {clinical_questions}".lower()))
        & _SURGICAL_MISMATCH_TERMS
    )

    for cand in candidates:
        tier, score = _score_relevance(
            cand,
            primary_phrases=primary_phrases,
            related_phrases=related_phrases,
            primary_tokens=primary_tokens,
            question_tokens=question_tokens,
            query_surgical_terms=query_surgical_terms,
        )
        cand.relevance_tier = tier
        cand.relevance_score = score
        cand.passage_score = compute_passage_score(cand)

    return sorted(
        candidates,
        key=lambda c: (
            -c.relevance_tier,
            -c.evidence_rank,
            int(c.is_preprint),
            int(c.missing_pub_type),
            -c.relevance_score,
            -c.year_int,
            -c.passage_score,
            -int(c.has_pmc_full_text),
            c.citation.lower(),
        ),
    )
