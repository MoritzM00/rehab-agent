"""Offline attribution checks independent of retrieval and synthesis."""

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rehab_agent.utils.identifiers import extract_citations_from_text

ClaimFlag = Literal[
    "source_outside_reviewed_set",
    "contradiction_phrase_detected",
    "precision_requires_review",
    "depth_requirement_unmet",
]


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
    """Screening signals for an attributed sentence. Only passage review can judge support."""

    text: str
    cited_ids: list[str]
    flags: list[ClaimFlag]
    verdict: Literal["unreviewed"] = "unreviewed"

    @property
    def flagged(self) -> bool:
        return bool(self.flags)

    def export(self) -> dict[str, object]:
        return dict(cited_ids=self.cited_ids, verdict=self.verdict, flags=self.flags)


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

        flags: list[ClaimFlag] = []
        if not cited_set.issubset(allowed_relevant):
            flags.append("source_outside_reviewed_set")

        # Source overlap suggests a review task. It cannot identify the claim
        # being made or distinguish endorsement from a negated quotation.
        rules = [rule for rule in article.rules if cited_set.intersection(rule.supporting_ids)]
        if any(
            phrase.lower() in lower_text for rule in rules for phrase in rule.contradiction_phrases
        ):
            flags.append("contradiction_phrase_detected")

        if _PRECISE_DOSE_RE.search(text) and any(
            extracted_depth.get(cid) != "full_text" for cid in cited_set & scope_only_ids
        ):
            flags.append("precision_requires_review")

        if any(
            rule.required_depth == "full_text"
            and not any(
                extracted_depth.get(cid) == "full_text"
                for cid in cited_set.intersection(rule.supporting_ids)
            )
            for rule in rules
        ):
            flags.append("depth_requirement_unmet")

        results.append(ClaimCheckResult(text=text, cited_ids=cited_ids, flags=flags))
    return results
