"""Structured per-stage and per-provider diagnostics for the research pipeline."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from rehab_agent.storage.models import KBTopicDetail


@dataclass(frozen=True)
class SearchQueryHit:
    """Single paper hit returned by a search query, user reference, or local cache."""

    provider: str
    query: str
    citation: str
    was_duplicate: bool
    query_role: str = ""


@dataclass
class ProviderDiagnostic:
    """Structured telemetry for an optional discovery provider (e.g. OpenAlex)."""

    provider: str
    status: str
    trigger_reason: str = ""
    query: str = ""
    requests: int = 0
    retries: int = 0
    latency_ms: float = 0.0
    candidates_returned: int = 0
    verified_added: int = 0
    overlapped_existing: int = 0
    excluded_counts: dict[str, int] = field(default_factory=dict)
    error: str | None = None


@dataclass
class PipelineDiagnostics:
    """Optional per-stage telemetry collected during a research pipeline run."""

    pubmed_queries: list[str] = field(default_factory=list)
    raw_hits: list[SearchQueryHit] = field(default_factory=list)
    provider_diagnostics: list[ProviderDiagnostic] = field(default_factory=list)
    merged_papers: list[str] = field(default_factory=list)
    shortlisted_papers: list[str] = field(default_factory=list)
    full_text_requested: list[str] = field(default_factory=list)
    extracted_papers: dict[str, str] = field(default_factory=dict)
    extracted_modes: dict[str, str] = field(default_factory=dict)
    cited_sources: list[str] = field(default_factory=list)
    stripped_unverified: list[str] = field(default_factory=list)
    kb_updated: bool = False
    synthesis_status: str = ""
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def record_llm_usage(self, usage: Mapping[str, object] | None) -> None:
        self.llm_calls += 1
        if not usage:
            return
        inp = usage.get("input_tokens")
        out = usage.get("output_tokens")
        tot = usage.get("total_tokens")
        if isinstance(inp, int) and not isinstance(inp, bool):
            self.input_tokens += inp
        if isinstance(out, int) and not isinstance(out, bool):
            self.output_tokens += out
        if isinstance(tot, int) and not isinstance(tot, bool):
            self.total_tokens += tot

    def record_synthesis(
        self,
        *,
        kb_updated: bool,
        can_synthesize: bool,
        stripped_unverified: Sequence[str],
        kb_entry: KBTopicDetail | None,
    ) -> None:
        self.kb_updated = kb_updated
        self.stripped_unverified = list(stripped_unverified)
        if kb_updated and kb_entry is not None:
            self.cited_sources = [s["citation"] for s in kb_entry["verified_sources"]]
            self.synthesis_status = "saved"
        elif not can_synthesize:
            self.synthesis_status = "no_sources"
        elif stripped_unverified:
            self.synthesis_status = "invalid_citations"
        else:
            self.synthesis_status = "skipped"
