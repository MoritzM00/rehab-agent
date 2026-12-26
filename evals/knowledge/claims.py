"""Offline attribution checks independent of retrieval and synthesis."""

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rehab_agent.utils.identifiers import extract_citations_from_text

ClaimVerdict = Literal["unreviewed", "unsupported", "unsupported_precision", "contradicted"]


class ClaimRule(BaseModel):
    """Reviewed claim expectation for deterministic attribution grading."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    claim_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    supporting_ids: list[str] = Field(min_length=1)
    required_depth: Literal["abstract_only", "full_text"] = "abstract_only"
    forbid_precise_dose_from_abstract: bool = False
    contradiction_phrases: list[str] = Field(default_factory=list)


class Article(BaseModel):
    """The output and evidence boundaries of one synthesis run."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    body_md: str
    allowed_ids: list[str]
    scope_only_ids: list[str] = Field(default_factory=list)
    extracted_depth: dict[str, Literal["abstract_only", "full_text", "none"]]
    rules: list[ClaimRule] = Field(default_factory=list)


@dataclass(frozen=True)
class ClaimCheckResult:
    """Grading outcome for one attributed claim extracted from synthesis text."""

    text: str
    cited_ids: list[str]
    verdict: ClaimVerdict
    reason: str

    @property
    def flagged(self) -> bool:
        return self.verdict != "unreviewed"

    def export(self) -> dict[str, object]:
        return dict(cited_ids=self.cited_ids, verdict=self.verdict, reason=self.reason)


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_PRECISE_DOSE_RE = re.compile(
    r"\b(?:"
    r"\d+\s*[x×]\s*\d+"
    r"|\d+\s*(?:sets?|reps?|repetitions?)"
    r"|\d+\s*(?:times?\s*(?:per|a)\s*week|days?\s*(?:per|a)\s*week|x/week)"
    r"|\d+\s*(?:weeks?|months?)\s*(?:protocol|program|duration)"
    r"|for\s+\d+\s*(?:weeks?|months?)"
    r")\b",
    re.IGNORECASE,
)


def extract_attributed_claims(body_md: str) -> list[tuple[str, list[str]]]:
    """Split synthesis Markdown into attributed claims with their inline citation IDs."""
    claims: list[tuple[str, list[str]]] = []
    for raw_segment in _SENTENCE_SPLIT_RE.split(body_md.strip()):
        segment = raw_segment.strip()
        if not segment:
            continue
        cited = extract_citations_from_text(segment, include_youtube=True, include_pmcid=True)
        if cited:
            claims.append((segment, cited))
    return claims


def grade_claims(article: Article) -> list[ClaimCheckResult]:
    """Screen attributed claims. Semantic support requires passage review."""
    allowed_relevant = set(article.allowed_ids)
    scope_only_ids = set(article.scope_only_ids)
    extracted_depth = article.extracted_depth
    for rule in article.rules:
        if rule.forbid_precise_dose_from_abstract:
            scope_only_ids.update(rule.supporting_ids)

    results: list[ClaimCheckResult] = []
    for text, cited_ids in extract_attributed_claims(article.body_md):
        lower_text = text.lower()
        cited_set = set(cited_ids)

        if not cited_set.issubset(allowed_relevant):
            results.append(
                ClaimCheckResult(
                    text=text,
                    cited_ids=cited_ids,
                    verdict="unsupported",
                    reason="unrelated_or_unreviewed_source",
                )
            )
            continue

        contradicted = False
        for rule in article.rules:
            if not (cited_set & set(rule.supporting_ids)):
                continue
            if any(phrase.lower() in lower_text for phrase in rule.contradiction_phrases):
                results.append(
                    ClaimCheckResult(
                        text=text,
                        cited_ids=cited_ids,
                        verdict="contradicted",
                        reason="contradicts_reviewed_evidence",
                    )
                )
                contradicted = True
                break
        if contradicted:
            continue

        if _PRECISE_DOSE_RE.search(text):
            scope_only_cited = [
                cid
                for cid in cited_ids
                if cid in scope_only_ids
                and extracted_depth.get(cid, "abstract_only") != "full_text"
            ]
            if scope_only_cited:
                results.append(
                    ClaimCheckResult(
                        text=text,
                        cited_ids=cited_ids,
                        verdict="unsupported_precision",
                        reason="precise_dose_from_scope_only_abstract",
                    )
                )
                continue

        depth_failed = False
        for rule in article.rules:
            if rule.required_depth != "full_text":
                continue
            overlap = cited_set & set(rule.supporting_ids)
            if overlap and not any(extracted_depth.get(cid) == "full_text" for cid in overlap):
                results.append(
                    ClaimCheckResult(
                        text=text,
                        cited_ids=cited_ids,
                        verdict="unsupported",
                        reason="insufficient_extraction_depth",
                    )
                )
                depth_failed = True
                break
        if depth_failed:
            continue

        results.append(
            ClaimCheckResult(
                text=text,
                cited_ids=cited_ids,
                verdict="unreviewed",
                reason="requires_passage_review",
            )
        )
    return results
