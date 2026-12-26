"""One disposable Coach conversation, shared by interactive and scripted runs."""

import json
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from strands import Agent
from strands.hooks.events import AfterToolCallEvent, BeforeModelCallEvent, BeforeToolCallEvent
from strands.hooks.registry import HookProvider, HookRegistry
from strands.models import Model
from strands.models.gemini import GeminiModel

from evals.coach.seed import Library, midnight, seed
from rehab_agent.agent import FrozenSession, create_rehab_agent
from rehab_agent.config import Settings
from rehab_agent.storage.models import PlanRecord
from rehab_agent.tools.research.pipeline.llm import (
    PipelineStageName,
    StageLLMResponse,
    extract_agent_usage,
)
from rehab_agent.tools.responses import tool_json
from rehab_agent.tracing import SimpleTraceHook, summarize_session_usage

LOCAL_TOOLS = {
    "get_patient_overview",
    "get_condition_details",
    "save_condition",
    "save_rehab_plan",
    "log_checkin",
    "search_local_knowledge",
    "list_topic_kbs",
    "read_topic_kb",
    "list_exercise_cards",
    "get_exercise_cards",
    "prepare_exercise_cards",
}


class BudgetExhausted(RuntimeError):
    pass


@dataclass
class Budget(HookProvider):
    limit: int
    calls: int = field(default=0, init=False)
    blocked: bool = field(default=False, init=False)
    _lock: Lock = field(default_factory=Lock, init=False)

    def __post_init__(self) -> None:
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("EVAL_MAX_MODEL_CALLS must be a positive integer")

    def register_hooks(self, registry: HookRegistry, **kwargs: object) -> None:
        registry.add_callback(BeforeModelCallEvent, self.before_model)

    def before_model(self, event: BeforeModelCallEvent) -> None:
        with self._lock:
            if self.calls >= self.limit:
                self.blocked = True
                event.cancel = "Model call budget exhausted"
            else:
                self.calls += 1


@dataclass
class Outcome:
    name: str
    inputs: dict[str, object]
    result: str = ""

    @property
    def denied(self) -> bool:
        try:
            payload = json.loads(self.result)
        except ValueError:
            return False
        return isinstance(payload, dict) and payload.get("status") == "unavailable"


class Guard(HookProvider):
    def __init__(self, budget: Budget) -> None:
        self.budget = budget
        self.outcomes: list[Outcome] = []
        self.pending: dict[str, Outcome] = {}

    def register_hooks(self, registry: HookRegistry, **kwargs: object) -> None:
        self.budget.register_hooks(registry)
        registry.add_callback(BeforeToolCallEvent, self.before)
        registry.add_callback(AfterToolCallEvent, self.after)

    def before(self, event: BeforeToolCallEvent) -> None:
        call = event.tool_use
        outcome = Outcome(call["name"], dict(call["input"]))
        self.outcomes.append(outcome)
        self.pending[call["toolUseId"]] = outcome
        if outcome.name not in LOCAL_TOOLS:
            event.cancel_tool = tool_json("unavailable", tool=outcome.name, reason="Frozen library")

    def after(self, event: AfterToolCallEvent) -> None:
        outcome = self.pending.pop(event.tool_use["toolUseId"])
        outcome.result = "\n".join(block.get("text", "") for block in event.result["content"])


@dataclass
class Session:
    library: Library
    agent: Agent
    trace: SimpleTraceHook
    guard: Guard
    reason: str = "completed"

    @property
    def outcomes(self) -> list[Outcome]:
        return self.guard.outcomes

    def turn(self, message: str) -> str:
        budget = self.guard.budget
        if budget.calls >= budget.limit:
            self.reason = "budget_exhausted"
            raise BudgetExhausted
        result = self.agent(message)
        if budget.blocked:
            self.reason = "budget_exhausted"
            raise BudgetExhausted
        return str(result).strip()

    def plans(self) -> list[PlanRecord]:
        db = self.library.db
        return [plan for c in db.list_conditions() if (plan := db.get_latest_plan(c["id"]))]

    def summary(self) -> dict[str, object]:
        return dict(
            tools=Counter(o.name for o in self.outcomes),
            denied=Counter(o.name for o in self.outcomes if o.denied),
            model_calls=self.guard.budget.calls,
            usage=summarize_session_usage(self.trace.trace_file)["totals"],
            reason=self.reason,
        )


def live_models(settings: Settings) -> tuple[Model, Model]:
    if not settings.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is required for live evaluations")
    client = {
        "api_key": settings.gemini_api_key,
        "http_options": {"retry_options": {"attempts": 1}},
    }
    return (
        GeminiModel(
            client_args=client, model_id=settings.gemini_model_id, params={"temperature": 0.3}
        ),
        GeminiModel(
            client_args=client, model_id=settings.research_model_id, params={"temperature": 0.1}
        ),
    )


@contextmanager
def conversation(
    *,
    coach: Model,
    verifier: Model,
    budget: Budget,
    settings: Settings | None = None,
    observe_audit: Callable[[str], None] | None = None,
) -> Generator[Session]:
    with TemporaryDirectory(prefix="rehab-eval-") as directory:
        root = Path(directory)
        library = seed(root)
        local = (
            replace(settings, data_dir=root, youtube_api_key=None, ncbi_email=None)
            if settings
            else Settings("", "scripted", root)
        )
        guard = Guard(budget)

        def verify(
            *,
            stage: PipelineStageName,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
        ) -> StageLLMResponse:
            if observe_audit:
                observe_audit(user_prompt)
            judge = Agent(
                model=verifier,
                system_prompt=system_prompt,
                hooks=[budget],
                retry_strategy=None,
                callback_handler=None,
            )
            result = judge(user_prompt, limits={"turns": 2})
            if budget.blocked:
                raise BudgetExhausted
            return StageLLMResponse(text=str(result), usage=extract_agent_usage(result))

        agent, trace = create_rehab_agent(
            settings=local,
            db=library.db,
            session_id="evaluation",
            show_traces_in_cli=False,
            frozen=FrozenSession(
                coach, verify, library.kb, midnight(library.manifest.evaluation_date), guard
            ),
        )
        yield Session(library, agent, trace, guard)
