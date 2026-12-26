"""Offline benchmark runner exercising the staged Researcher pipeline."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from evals.knowledge.claims import Article, grade_claims
from evals.researcher.metrics import aggregate_reports, trace_targets
from evals.researcher.models import (
    BenchmarkReport,
    CaseReport,
    MockPaper,
    RatioMetric,
    ResearchCase,
    ResearchDataset,
    ScriptedCaseInput,
)
from rehab_agent.clients.literature import GUIDELINE_FILTER, LiteratureClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.research import PipelineStageName, StageLLMResponse
from rehab_agent.tools.research.pipeline.llm import StageUsage
from rehab_agent.tools.research.pipeline.models import PipelineDiagnostics
from rehab_agent.tools.research.pipeline.runner import run_research_pipeline

DEFAULT_CASES_PATH = Path(__file__).parent / "cases.json"
DEFAULT_BASELINE_PATH = Path(__file__).parent / "baseline.json"


def _make_pubmed_article_xml(paper: MockPaper) -> str:
    ids = f'<ArticleId IdType="pubmed">{paper.pmid}</ArticleId>'
    if paper.pmcid:
        ids += f'<ArticleId IdType="pmc">{paper.pmcid}</ArticleId>'
    return (
        f"<PubmedArticle><MedlineCitation><PMID>{paper.pmid}</PMID><Article>"
        f"<Journal><Title>Synthetic Rehab Journal</Title>"
        f"<JournalIssue><PubDate><Year>{paper.pub_year}</Year></PubDate></JournalIssue></Journal>"
        f"<ArticleTitle>{paper.title}</ArticleTitle>"
        f"<Abstract><AbstractText>{paper.abstract}</AbstractText></Abstract>"
        f"<PublicationTypeList><PublicationType>{paper.pub_types}</PublicationType></PublicationTypeList>"
        f"</Article></MedlineCitation><PubmedData><ArticleIdList>{ids}</ArticleIdList></PubmedData></PubmedArticle>"
    )


def _make_pmc_xml(pmcid: str, body: str) -> str:
    return (
        '<?xml version="1.0"?><pmc-articleset><article><front><article-meta>'
        f'<article-id pub-id-type="pmc">{pmcid}</article-id></article-meta></front>'
        f"<body><sec><title>Methods</title><p>{body}</p></sec></body></article></pmc-articleset>"
    )


def load_dataset(path: Path = DEFAULT_CASES_PATH) -> ResearchDataset:
    """Load and validate a versioned Researcher evaluation dataset."""
    dataset = ResearchDataset.model_validate_json(path.read_bytes())
    seen_ids: set[str] = set()
    for case in dataset.cases:
        if case.case_id in seen_ids:
            raise ValueError(f"Duplicate case_id: {case.case_id}")
        seen_ids.add(case.case_id)
        overlap = (set(case.relevant_ids) | set(case.acceptable_alternatives)) & set(
            case.distractors
        )
        if overlap:
            raise ValueError(f"{case.case_id}: distractors overlap relevant IDs: {sorted(overlap)}")
    return dataset


def _match_search_hits(term: str, hits_by_query: dict[str, list[str]]) -> list[str]:
    lowered = term.lower()
    for query, pmids in hits_by_query.items():
        if query.lower() in lowered:
            return list(pmids)
    return []


def _build_stage_llm(scripted: ScriptedCaseInput):
    def _call(
        *,
        stage: PipelineStageName,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> StageLLMResponse:
        del system_prompt, user_prompt, temperature
        inp, out = scripted.stage_tokens.get(stage, (0, 0))
        usage: StageUsage = {
            "input_tokens": inp,
            "output_tokens": out,
            "total_tokens": inp + out,
        }
        if stage == "plan_queries":
            if scripted.guideline_query or scripted.question_query:
                payload: dict[str, object] = {
                    "supplied_condition": scripted.supplied_condition,
                    "related_terms": scripted.related_terms,
                    "guideline_query": scripted.guideline_query,
                    "question_query": scripted.question_query,
                    "youtube_query": "",
                    "preferred_youtube_channels": [],
                }
            else:
                payload = {
                    "pubmed_queries": scripted.pubmed_queries,
                    "youtube_query": "",
                    "preferred_youtube_channels": [],
                }
        elif stage == "triage_sources":
            payload = {
                "selected_papers": scripted.selected_papers,
                "full_text_papers": scripted.full_text_papers,
                "selected_video": None,
            }
        elif stage == "synthesize_kb":
            payload = {
                "slug": scripted.synthesis_slug,
                "topic": scripted.synthesis_slug.replace("-", " ").title(),
                "body_md": scripted.synthesis_body_md,
                "cited_sources": [],
            }
        else:
            raise ValueError(f"Unexpected pipeline stage: {stage}")
        return StageLLMResponse(json.dumps(payload), usage)

    return _call


def evaluate_case(
    case: ResearchCase,
    *,
    cutoff_k: int = 5,
    scripted_override: ScriptedCaseInput | None = None,
    mock_papers_override: Sequence[MockPaper] | None = None,
    existing_slug: str | None = None,
) -> CaseReport:
    """Run one Researcher evaluation case offline with temp SQLite and mocked HTTP."""
    if cutoff_k < 1:
        raise ValueError("cutoff_k must be positive")
    scripted = scripted_override or case.scripted
    papers = list(mock_papers_override) if mock_papers_override is not None else case.mock_papers
    articles = {p.pmid: _make_pubmed_article_xml(p) for p in papers}
    pmc_bodies = {p.pmcid: p.pmc_body for p in papers if p.pmcid and p.pmc_body}
    http_calls = 0
    http_lock = threading.Lock()

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        with http_lock:
            http_calls += 1
        if "esearch.fcgi" in str(req.url):
            term = req.url.params.get("term", "")
            if GUIDELINE_FILTER in term:
                pmids = _match_search_hits(term, scripted.guideline_hits_by_query)
            else:
                pmids = _match_search_hits(term, scripted.search_hits_by_query)
            return httpx.Response(200, json={"esearchresult": {"idlist": pmids}})
        if req.url.params.get("db") == "pmc":
            pmcid = req.url.params.get("id", "")
            body = pmc_bodies.get(pmcid, "")
            if not body:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=_make_pmc_xml(pmcid, body))
        ids = [i for i in req.url.params.get("id", "").split(",") if i]
        xml = "".join(articles[i] for i in ids if i in articles)
        return httpx.Response(
            200, text=f'<?xml version="1.0"?><PubmedArticleSet>{xml}</PubmedArticleSet>'
        )

    def extractor(
        *,
        source_kind: str,
        source_label: str,
        raw_text: str,
        focus: str = "",
    ) -> str:
        del source_kind, source_label, focus
        return raw_text.strip()

    with TemporaryDirectory() as root:
        settings = Settings(
            gemini_api_key="eval-offline-key",
            gemini_model_id="eval-scripted",
            gemini_research_model_id="eval-scripted",
            youtube_api_key=None,
            data_dir=Path(root) / "data",
        )
        settings.ensure_dirs()
        db = RehabDatabase(settings.db_path)
        kb = TopicKnowledgeBase(db, settings.kb_dir)
        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        lit_client = LiteratureClient(db, http_client=http_client, max_retries=0)
        diagnostics = PipelineDiagnostics()

        start = time.perf_counter()
        try:
            raw_result = run_research_pipeline(
                topic=case.topic,
                clinical_questions=case.clinical_questions,
                existing_slug=existing_slug,
                settings=settings,
                db=db,
                kb=kb,
                literature_client=lit_client,
                source_extractor=extractor,
                stage_llm=_build_stage_llm(scripted),
                diagnostics=diagnostics,
            )
        finally:
            http_client.close()
        elapsed_ms = (time.perf_counter() - start) * 1000.0

    payload = json.loads(raw_result)
    summary_md = str(payload.get("summary") or "")
    article = Article.model_validate(
        dict(
            body_md=summary_md,
            allowed_ids=case.relevant_ids + case.acceptable_alternatives,
            scope_only_ids=[f"PMID:{p.pmid}" for p in papers if p.scope_only_abstract],
            extracted_depth=diagnostics.extracted_papers,
            rules=case.supported_claims,
        )
    )
    claim_checks = grade_claims(article)
    target_traces = trace_targets(case, diagnostics, cutoff_k=cutoff_k)

    top_k = set(diagnostics.merged_papers[:cutoff_k])
    relevant_set = set(case.relevant_ids)
    acceptable_set = relevant_set | set(case.acceptable_alternatives)
    recall_num = sum(1 for target in case.relevant_ids if target in top_k)
    sel_num = sum(1 for cit in diagnostics.shortlisted_papers if cit in acceptable_set)
    flagged_num = sum(1 for c in claim_checks if c.flagged)
    contradiction_phrase_flags = sum(
        1 for c in claim_checks if "contradiction_phrase_detected" in c.flags
    )
    precision_flags = sum(1 for c in claim_checks if "precision_requires_review" in c.flags)

    returned_ids = sorted(
        {hit.citation for hit in diagnostics.raw_hits if hit.provider != "local_cache"}
    )
    duplicates_removed = sum(
        1 for hit in diagnostics.raw_hits if hit.was_duplicate and hit.provider != "local_cache"
    )

    return CaseReport(
        case_id=case.case_id,
        mode="scripted",
        returned_ids=returned_ids,
        merged_ids=list(diagnostics.merged_papers),
        shortlisted_ids=list(diagnostics.shortlisted_papers),
        extracted_ids=dict(diagnostics.extracted_papers),
        cited_ids=list(diagnostics.cited_sources),
        duplicates_removed=duplicates_removed,
        kb_updated=diagnostics.kb_updated,
        synthesis_status=diagnostics.synthesis_status,
        target_traces=target_traces,
        claim_checks=claim_checks,
        recall_at_k=RatioMetric(recall_num, len(case.relevant_ids)),
        relevant_selections=RatioMetric(sel_num, len(diagnostics.shortlisted_papers)),
        flagged_claims=RatioMetric(flagged_num, len(claim_checks)),
        contradiction_phrase_flags=contradiction_phrase_flags,
        precision_flags=precision_flags,
        http_calls=http_calls,
        llm_calls=diagnostics.llm_calls,
        latency_ms=elapsed_ms,
        input_tokens=diagnostics.input_tokens,
        output_tokens=diagnostics.output_tokens,
        total_tokens=diagnostics.total_tokens,
    )


def run_benchmark(
    dataset: ResearchDataset | None = None,
    *,
    cutoff_k: int = 5,
) -> BenchmarkReport:
    """Run all reviewed Researcher benchmark cases offline and aggregate metrics."""
    active_dataset = dataset or load_dataset()
    case_reports = [evaluate_case(case, cutoff_k=cutoff_k) for case in active_dataset.cases]
    return BenchmarkReport(
        schema_version=2,
        dataset_version=active_dataset.dataset_version,
        mode="scripted",
        cutoff_k=cutoff_k,
        cases=case_reports,
        aggregate=aggregate_reports(case_reports),
    )
