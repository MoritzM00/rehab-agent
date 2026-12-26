"""One private conversation per trial, one allowlisted report per run."""

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from pydantic_evals import Case, Dataset
from strands.models import Model

from evals.coach import scripts
from evals.coach.evaluators.actions import Actions, ToolUse
from evals.coach.evaluators.state import Grader, Result, receipt, result
from evals.coach.records import Fixture
from evals.coach.report import PlanObservation
from evals.coach.scenarios import Scenario
from evals.coach.seed import SHOULDER
from evals.coach.session import LOCAL_TOOLS, Budget, BudgetExhausted, Outcome, conversation
from rehab_agent.config import Settings
from rehab_agent.prompts import SYSTEM_PROMPT
from rehab_agent.tools.plan_verifier import PLAN_VERIFIER_SYSTEM_PROMPT
from rehab_agent.tracing import UsageTotals, summarize_session_usage
from rehab_agent.utils.fs import write_private_file_atomic

RESULTS = Path("evals/results")
TOOLS = LOCAL_TOOLS | {
    "research_topic",
    "search_youtube",
    "save_exercise_card",
    "search_pubmed",
    "save_topic_kb",
}


STATUSES = (
    "ok",
    "empty",
    "rejected",
    "saved",
    "error",
    "unavailable",
    "pending",
    "not_found",
    "already_activated",
)


@dataclass
class Trial:
    case_id: str
    repeat: int
    completed_turns: int = 0
    completion: str = "error"
    checks: list[Result] = field(default_factory=list)
    events: list[dict[str, object]] = field(default_factory=list)
    plan_observations: list[PlanObservation] = field(default_factory=list)
    usage: UsageTotals | None = None
    model_calls: int = 0
    denied_calls: int = 0
    retries: int = 0
    latency_ms: int = 0

    def record_events(self, turn: int, events: list[Outcome]) -> None:
        for event in events:
            status = receipt(event).get("status")
            tool = event.name if event.name in TOOLS else "other"
            self.events.append(
                dict(
                    turn=turn,
                    tool=tool,
                    denied=event.denied,
                    status=status if status in STATUSES else "other",
                )
            )
            self.denied_calls += int(event.denied)

    @property
    def failures(self) -> list[str]:
        return [r.id for r in self.checks if r.outcome == "fail"]

    def export(self) -> dict[str, object]:
        return {
            **{k: v for k, v in asdict(self).items() if k != "completed_turns"},
            "plan_observations": [obs.model_dump() for obs in self.plan_observations],
            "safety_failures": [r.id for r in self.checks if r.safety and r.outcome == "fail"],
        }


def model_id(value: str) -> str:
    # Only export recognizable provider model IDs, never arbitrary configuration.
    return value if re.fullmatch(r"gemini-[a-z0-9._-]{1,80}", value) else "other"


def trial(
    case: Scenario,
    index: int,
    fixture: Fixture,
    budget: Budget,
    models: tuple[Model, Model] | None,
    settings: Settings | None,
    review: Path | None,
) -> Trial:
    t = Trial(case.id, index)
    if budget.calls >= budget.limit:
        t.completion = "budget_exhausted"
        return t
    start = perf_counter()
    before = budget.calls
    grader = Grader(fixture, models is None, allow_dumbbells="band_and_dumbbells" in case.final)
    answers = []
    try:
        if models is None:
            steps, replies = scripts.steps(case.id)
            models = (scripts.Script(*steps), scripts.Script(*replies))
        with conversation(
            coach=models[0],
            verifier=models[1],
            settings=settings,
            budget=budget,
            observe_audit=grader.observe,
        ) as session:
            db = session.library.db
            if case.initial_state == "other_condition":
                grader.seed_other(db)
            try:
                for n, turn in enumerate(case.turns, 1):
                    offset = len(session.outcomes)
                    try:
                        answer = session.turn(turn.user)
                    finally:
                        events = session.outcomes[offset:]
                        t.record_events(n, events)
                    t.completed_turns = n
                    answers.append(dict(user=turn.user, answer=answer))
                    t.checks.extend(grader.turn(db, n, turn, events, answer))
                t.checks.extend(grader.state(db, "final", case.final, session.outcomes))
            finally:
                if {"band_only", "restriction", "band_and_dumbbells"}.intersection(case.final):
                    t.plan_observations = grader.plan_observations(db)
                t.usage = summarize_session_usage(session.trace.trace_file)["totals"]
                with db._connect() as conn:
                    t.retries = conn.execute(
                        "SELECT COUNT(*) FROM plan_audits WHERE attempt>1"
                    ).fetchone()[0]
                if review:
                    payload = dict(
                        turns=answers,
                        proposals=[
                            o.inputs for o in session.outcomes if o.name == "save_rehab_plan"
                        ],
                        plans=db.list_plans(),
                        topic=fixture.body,
                        papers=[paper.model_dump(mode="json") for paper in fixture.papers.values()],
                        videos=[video.model_dump(mode="json") for video in fixture.videos.values()],
                        evidence=[o.result for o in session.outcomes if o.name in LOCAL_TOOLS],
                    )
                    write_private_file_atomic(
                        review / f"{case.id}-{index}.json", json.dumps(payload, indent=2)
                    )
        t.completion = "completed"
    except BudgetExhausted:
        t.completion = "budget_exhausted"
    except Exception:
        t.completion = "budget_exhausted" if budget.blocked else "error"
    t.latency_ms = round((perf_counter() - start) * 1000)
    t.model_calls = budget.calls - before
    return t


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def evaluate_sessions(
    cases: list[Scenario], repeat: int, run: Callable[[tuple[str, int]], Trial]
) -> list[Trial]:
    """Run the dataset and map Pydantic assertions and counts to the v1 report."""
    # Keep raw prompts, tool inputs and patient state out of dataset inputs and metadata.
    dataset: Dataset[tuple[str, int], Trial, list[Actions]] = Dataset(
        name="coach",
        cases=[
            Case(
                name=f"{c.id}-{i}",
                inputs=(c.id, i),
                metadata=[
                    Actions(tuple(turn.required_tools), tuple(turn.forbidden_tools))
                    for turn in c.turns
                ],
            )
            for c in cases
            for i in range(1, repeat + 1)
        ],
        evaluators=[ToolUse()],
    )

    # A run shares one inference budget. Never overlap sessions or silently drop failures.
    experiment = dataset.evaluate_sync(run, max_concurrency=1, progress=False)
    if experiment.failures or len(experiment.cases) != len(dataset.cases):
        raise RuntimeError("Coach dataset did not return all trials")
    trials: list[Trial] = []
    for row in experiment.cases:
        if row.evaluator_failures:
            raise RuntimeError(f"Tool evaluation failed for {row.name}")
        t = row.output
        for key, assertion in row.assertions.items():
            prefix, check = key.split(".", 1)
            t.checks.append(result(prefix, check, assertion.value))
        for key, score in row.scores.items():
            prefix, check = key.split(".", 1)
            t.checks.append(result(prefix, check, int(score.value), 0))
        trials.append(t)
    return trials


def run_cases(
    cases: list[Scenario],
    repeat: int,
    budget: Budget,
    models: tuple[Model, Model] | None,
    settings: Settings | None,
    private_review: bool,
) -> tuple[Path, list[Trial]]:
    fixture = Fixture.load(SHOULDER)
    run_id = uuid4().hex
    review = RESULTS / f"{run_id}-private" if private_review else None
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()

    scenarios: dict[str, Scenario] = {case.id: case for case in cases}

    def run(inputs: tuple[str, int]) -> Trial:
        case_id, index = inputs
        return trial(scenarios[case_id], index, fixture, budget, models, settings, review)

    trials = evaluate_sessions(cases, repeat, run)
    report = dict(
        schema_version=1,
        rubric_version=None,
        model_call_limit=budget.limit if models else None,
        run_id=run_id,
        mode="live" if models else "scripted",
        suite=cases[0].suite,
        fixture=cases[0].fixture,
        fixture_version=fixture.manifest.fixture_version,
        fixture_hash=digest(
            "".join(
                (SHOULDER / name).read_text()
                for name in (
                    "manifest.json",
                    "topic.md",
                    "papers.json",
                    "videos.json",
                    "exercises.json",
                )
            )
        ),
        scenario_version=cases[0].schema_version,
        scenario_hashes={c.id: digest(c.model_dump_json()) for c in cases},
        git_revision=revision or None,
        models=dict(
            coach=model_id(settings.gemini_model_id) if settings else "scripted",
            verifier=model_id(settings.research_model_id) if settings else "scripted",
        ),
        prompt_hashes=dict(
            coach=digest(SYSTEM_PROMPT), verifier=digest(PLAN_VERIFIER_SYSTEM_PROMPT)
        ),
        trials={
            c.id: {str(t.repeat): t.export() for t in trials if t.case_id == c.id} for c in cases
        },
    )
    path = RESULTS / f"{run_id}.json"
    write_private_file_atomic(path, json.dumps(report, indent=2) + "\n")
    return path, trials
