"""Model-backed stages and their per-invocation accounting."""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import KBTopicDetail
from rehab_agent.tools.research.pipeline.llm import (
    PipelineStageName,
    PipelineTraceEmitter,
    StageLLMCallable,
    normalize_stage_response,
)
from rehab_agent.tools.research.pipeline.models import (
    ExtractionStageResult,
    PipelineDiagnostics,
    QueryPlan,
    SearchStageResult,
    TriageSelection,
    collect_allowed_citations,
    has_kb_eligible_citation,
)
from rehab_agent.tools.research.pipeline.parse import (
    default_query_plan,
    default_triage_selection,
    parse_query_plan,
    parse_synthesis_output,
    parse_triage_selection,
)
from rehab_agent.tools.research.pipeline.prompts import (
    QUERY_PLAN_SYSTEM_PROMPT,
    SYNTHESIS_SYSTEM_PROMPT,
    TRIAGE_SYSTEM_PROMPT,
    build_query_plan_prompt,
    build_synthesis_prompt,
    build_triage_prompt,
)
from rehab_agent.tools.responses import redact_secrets


@dataclass(frozen=True)
class SynthesisResult:
    kb_updated: bool
    kb_entry: KBTopicDetail | None
    resolved_slug: str | None
    summary: str
    stripped_unverified: list[str]
    warnings: list[str]
    read_warning: str | None


@dataclass
class ResearchStages:
    topic: str
    clinical_questions: str
    existing_kb_summary: str
    llm: StageLLMCallable
    emitter: PipelineTraceEmitter
    diagnostics: PipelineDiagnostics | None = None
    cancel_signal: threading.Event | None = None
    warnings: list[str] = field(default_factory=list, init=False)

    def _invoke(
        self, stage: PipelineStageName, system: str, prompt: str, temperature: float
    ) -> str:
        response = normalize_stage_response(
            self.llm(stage=stage, system_prompt=system, user_prompt=prompt, temperature=temperature)
        )
        self.emitter.record_usage(response.usage)
        if self.diagnostics is not None:
            self.diagnostics.record_llm_usage(response.usage)
        return response.text

    def plan_queries(self, trusted_channels: list[str]) -> QueryPlan:
        check_cancel_signal(self.cancel_signal, "Research cancelled by user.")
        with self.emitter.stage(
            "plan_queries",
            {"topic": self.topic, "clinical_questions": self.clinical_questions},
        ) as st:
            plan_prompt = build_query_plan_prompt(
                topic=self.topic,
                clinical_questions=self.clinical_questions,
                existing_kb_summary=self.existing_kb_summary,
                trusted_channels=trusted_channels,
            )
            plan: QueryPlan
            try:
                plan_text = self._invoke("plan_queries", QUERY_PLAN_SYSTEM_PROMPT, plan_prompt, 0.1)
                plan = parse_query_plan(
                    plan_text, topic=self.topic, clinical_questions=self.clinical_questions
                )
            except OperationCancelledError:
                raise
            except Exception as exc:
                plan = default_query_plan(self.topic, clinical_questions=self.clinical_questions)
                self.warnings.append(
                    f"Query planning failed ({type(exc).__name__}); used deterministic fallback."
                )
            if self.diagnostics is not None:
                self.diagnostics.pubmed_queries = list(plan.pubmed_queries)
            st.result_preview = json.dumps(
                {
                    "pubmed_queries": plan.pubmed_queries,
                    "youtube_query": plan.youtube_query,
                    "fallback": plan.used_fallback,
                }
            )

        return plan

    def triage_sources(self, search_res: SearchStageResult) -> TriageSelection:
        check_cancel_signal(self.cancel_signal, "Research cancelled by user.")
        with self.emitter.stage(
            "triage_sources",
            {
                "candidate_papers": len(search_res.papers),
                "candidate_videos": len(search_res.videos),
            },
        ) as st:
            if not search_res.papers and not search_res.videos:
                triage = TriageSelection([], [], None, [], used_fallback=False)
            else:
                triage_prompt = build_triage_prompt(
                    topic=self.topic,
                    clinical_questions=self.clinical_questions,
                    candidates=search_res,
                )
                try:
                    triage_text = self._invoke(
                        "triage_sources", TRIAGE_SYSTEM_PROMPT, triage_prompt, 0.1
                    )
                    triage = parse_triage_selection(triage_text, candidates=search_res)
                except OperationCancelledError:
                    raise
                except Exception as exc:
                    triage = default_triage_selection(search_res)
                    self.warnings.append(
                        f"Source triage failed ({type(exc).__name__}); used deterministic fallback."
                    )
            if self.diagnostics is not None:
                self.diagnostics.shortlisted_papers = list(triage.selected_papers)
                self.diagnostics.full_text_requested = list(triage.full_text_papers)
            st.result_preview = json.dumps(
                {
                    "selected_papers": triage.selected_papers,
                    "full_text_papers": triage.full_text_papers,
                    "selected_video": triage.selected_video,
                    "fallback": triage.used_fallback,
                }
            )

        return triage

    def synthesize(
        self,
        *,
        extracted: ExtractionStageResult,
        existing_kb: KBTopicDetail | None,
        clean_existing_slug: str | None,
        kb: TopicKnowledgeBase,
        configured_secrets: Sequence[str | None],
    ) -> SynthesisResult:
        kb_read_warning: str | None = None
        check_cancel_signal(self.cancel_signal, "Research cancelled by user.")
        ordered_allowed, allowed_set, allowed_pmcids, doi_aliases = collect_allowed_citations(
            extracted, existing_kb
        )
        can_synthesize = bool(
            extracted.papers or extracted.videos or extracted.auto_verified_citations
        )

        kb_updated = False
        kb_entry: KBTopicDetail | None = existing_kb
        resolved_slug = clean_existing_slug
        summary_text = ""
        synthesis_warnings: list[str] = []
        stripped_unverified: list[str] = []

        with self.emitter.stage(
            "save_topic_kb",
            {
                "topic": self.topic,
                "existing_slug": clean_existing_slug,
                "inspected_papers": len(extracted.papers),
                "inspected_videos": len(extracted.videos),
            },
        ) as st:
            if not can_synthesize:
                summary_text = (
                    f"No verifiable peer-reviewed papers or trusted-channel videos were "
                    f"retrieved for '{self.topic}'."
                )
                st.result_preview = json.dumps({"status": "skipped", "reason": "no_sources"})
            else:
                synth_prompt = build_synthesis_prompt(
                    topic=self.topic,
                    clinical_questions=self.clinical_questions,
                    existing_slug=clean_existing_slug,
                    existing_kb_summary=self.existing_kb_summary,
                    extracted=extracted,
                    allowed_citations=ordered_allowed,
                )
                synth_text = self._invoke(
                    "synthesize_kb", SYNTHESIS_SYSTEM_PROMPT, synth_prompt, 0.2
                )
                check_cancel_signal(self.cancel_signal, "Research cancelled by user.")

                synthesis = parse_synthesis_output(
                    synth_text,
                    topic=self.topic,
                    existing_slug=clean_existing_slug,
                    allowed_citations=allowed_set,
                    allowed_pmcids=allowed_pmcids,
                    doi_aliases=doi_aliases,
                )
                stripped_unverified = synthesis.stripped_unverified
                summary_text = synthesis.body_md

                if synthesis.malformed_json_fallback:
                    summary_text = ""
                    synthesis_warnings.append(
                        "Stage 5 synthesis returned malformed/truncated JSON; skipped saving to Topic KB."
                    )
                    st.result_preview = json.dumps(
                        {"status": "skipped", "reason": "malformed_json_fallback"}
                    )
                elif synthesis.stripped_unverified or not synthesis.cited_sources:
                    summary_text = ""
                    synthesis_warnings.append(
                        "Synthesis withheld due to missing or unverified citations. "
                        "Retrieved sources require review before use."
                    )
                    st.result_preview = json.dumps(
                        {"status": "skipped", "reason": "invalid_citations"}
                    )
                elif has_kb_eligible_citation(synthesis.cited_sources, extracted, existing_kb):
                    try:
                        saved = kb.save_topic(
                            topic=synthesis.topic,
                            slug=synthesis.slug,
                            body_md=synthesis.body_md,
                            cited_sources=synthesis.cited_sources,
                        )
                    except (ValueError, OSError, UnicodeDecodeError) as exc:
                        safe_err = redact_secrets(str(exc), secrets=configured_secrets)
                        synthesis_warnings.append(f"Failed to save Topic KB: {safe_err}")
                        st.result_preview = json.dumps({"status": "save_failed", "error": safe_err})
                    else:
                        kb_updated = True
                        resolved_slug = saved["slug"]
                        try:
                            kb_entry = kb.read_topic(saved["slug"])
                        except (OSError, UnicodeDecodeError) as exc:
                            kb_read_warning = f"Could not read saved Topic KB from disk: {exc}"
                        st.result_preview = json.dumps(
                            {
                                "status": "saved",
                                "slug": saved["slug"],
                                "evidence_tier": saved["evidence_tier"],
                                "source_count": saved["source_count"],
                            }
                        )
                else:
                    st.result_preview = json.dumps(
                        {"status": "skipped", "reason": "no_kb_eligible_sources"}
                    )

        check_cancel_signal(self.cancel_signal, "Research cancelled by user.")

        if self.diagnostics is not None:
            self.diagnostics.record_synthesis(
                kb_updated=kb_updated,
                can_synthesize=can_synthesize,
                stripped_unverified=stripped_unverified,
                kb_entry=kb_entry,
            )

        return SynthesisResult(
            kb_updated,
            kb_entry,
            resolved_slug,
            summary_text,
            stripped_unverified,
            synthesis_warnings,
            kb_read_warning,
        )
