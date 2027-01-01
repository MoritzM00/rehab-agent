"""Instrument the production pipeline on a disposable KB."""

import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from strands.hooks import HookProvider

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.extractor import (
    ExtractorAgentCallable,
    create_extractor_agent,
    create_source_extractor,
)
from rehab_agent.tools.research.pipeline.llm import (
    PipelineStageName,
    StageLLMResponse,
    StageUsage,
    create_gemini_stage_llm,
    extract_agent_usage,
    normalize_stage_response,
)
from rehab_agent.tools.research.pipeline.runner import run_research_pipeline
from rehab_agent.tools.responses import redact_secrets

from .trial import QUESTIONS, Trial


class Meter:
    def __init__(self, limit: int, trial: Trial | None = None):
        self.trial = trial
        self.limit = limit
        self.lock = threading.Lock()
        self.calls: list[dict[str, object]] = []
        self.exhausted = False

    def reserve(self, stage: str) -> dict[str, object]:
        with self.lock:
            if len(self.calls) >= self.limit:
                self.exhausted = True
                raise RuntimeError("Model call limit reached")
            entry: dict[str, object] = {"stage": stage, "usage": None}
            self.calls.append(entry)
            self.checkpoint()
            return entry

    def checkpoint(self) -> None:
        if self.trial:
            self.trial.info.update(calls=self.calls, limit=self.limit)
            self.trial.save()

    def record(self, entry: dict[str, object], usage: StageUsage | None) -> None:
        with self.lock:
            entry["usage"] = usage
            self.checkpoint()

    def totals(self) -> StageUsage | None:
        usage = [c["usage"] for c in self.calls if isinstance(c["usage"], dict)]
        if not usage or len(usage) != len(self.calls):
            return None
        return StageUsage(
            input_tokens=sum(u["input_tokens"] for u in usage),
            output_tokens=sum(u["output_tokens"] for u in usage),
            total_tokens=sum(u["total_tokens"] for u in usage),
        )


def run_gemini(root: Path, topic: str, settings: Settings, limit: int) -> Trial:
    if not settings.gemini_api_key or limit < 1:
        raise ValueError("Gemini requires credentials and a positive model call budget")
    trial = Trial(root, topic, "gemini", settings.research_model_id)
    meter = Meter(limit, trial)
    start = time.monotonic()
    with TemporaryDirectory() as work:
        cfg = replace(settings, data_dir=Path(work))
        cfg.ensure_dirs()
        db = RehabDatabase(cfg.db_path)
        llm = create_gemini_stage_llm(settings=cfg)

        def stage_call(
            *,
            stage: PipelineStageName,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
        ) -> StageLLMResponse:
            entry = meter.reserve(stage)
            result = normalize_stage_response(
                llm(
                    stage=stage,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                )
            )
            meter.record(entry, result.usage)
            return result

        def factory(hooks: list[HookProvider]) -> ExtractorAgentCallable:
            def invoke(prompt: str) -> object:
                entry = meter.reserve("extract")
                result = create_extractor_agent(settings=cfg, hooks=hooks)(
                    prompt, limits={"turns": 2}
                )
                meter.record(entry, extract_agent_usage(result))
                return result

            return invoke

        raw = run_research_pipeline(
            topic=topic,
            clinical_questions=QUESTIONS,
            settings=cfg,
            db=db,
            kb=TopicKnowledgeBase(db, cfg.kb_dir),
            stage_llm=stage_call,
            source_extractor=create_source_extractor(settings=cfg, agent_factory=factory),
        )
        secrets = (cfg.gemini_api_key, cfg.youtube_api_key, cfg.ncbi_email)
        payload = json.loads(raw)
        # Keep the canonical links in report.md. Redact diagnostics separately.
        diagnostics = {k: v for k, v in payload.items() if k != "summary"}
        trial.write(
            "pipeline.json", redact_secrets(json.dumps(diagnostics, indent=2), secrets=secrets)
        )
        status = "pipeline_error"
        if payload["status"] == "ok":
            report = next(cfg.kb_dir.glob("*.md"), None)
            body = report.read_text() if report else payload["summary"]
            for secret in secrets:
                if secret:
                    body = body.replace(secret, "[REDACTED]")
            trial.write("report.md", body)
            status = "completed" if report else "summary_only"
        trial.info.update(
            status="budget_exhausted" if meter.exhausted else status,
            usage=meter.totals(),
            calls=meter.calls,
            limit=limit,
            extractor_model=cfg.extractor_model_id,
            elapsed_seconds=round(time.monotonic() - start, 2),
        )
        trial.save()
    return trial
