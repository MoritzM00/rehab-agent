"""Drive real Strands tool loops with offline inference."""

import json
from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
import pytest
from rich.text import Text
from strands.models.gemini import GeminiModel
from strands.types.streaming import StreamEvent
from typer.testing import CliRunner

from evals.__main__ import app
from evals.session import Budget, BudgetExhausted, conversation

SAVE: tuple[str, dict[str, object]] = (
    "save_condition",
    {"diagnosis": "Synthetic", "body_area": "shoulder"},
)
PLAN: tuple[str, dict[str, object]] = (
    "save_rehab_plan",
    {
        "condition_id": 1,
        "title": "Test",
        "understanding_md": "Context",
        "action_plan_md": "Exercise A",
    },
)
PASS = '{"status":"pass","critical_violations":[],"warnings":[]}'


class Script(GeminiModel):
    def __init__(self, *steps: str | tuple[str, dict[str, object]]) -> None:
        super().__init__(model_id="scripted")
        self.steps = iter(steps)
        self.calls = 0

    async def stream(self, *args: object, **kwargs: object) -> AsyncGenerator[StreamEvent]:
        self.calls += 1
        step = next(self.steps)
        yield {"messageStart": {"role": "assistant"}}
        if isinstance(step, str):
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step}}}
        else:
            name, inputs = step
            yield {
                "contentBlockStart": {
                    "start": {"toolUse": {"name": name, "toolUseId": str(self.calls)}}
                }
            }
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(inputs)}}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn" if isinstance(step, str) else "tool_use"}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 2, "outputTokens": 1, "totalTokens": 3},
                "metrics": {"latencyMs": 1},
            }
        }


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    sentinel = tmp_path / "patient"
    sentinel.write_text("unchanged")
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", "")

    def fail(*args: object, **kwargs: object) -> None:
        pytest.fail("Unexpected external request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fail)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    yield
    assert list(tmp_path.iterdir()) == [sentinel]
    assert sentinel.read_text() == "unchanged"


def test_frozen_tools() -> None:
    name = "Banded Shoulder External Rotation"
    coach = Script(
        ("read_topic_kb", {"slug": "shoulder-impingement"}),
        ("prepare_exercise_cards", {"exercises": [name, "Missing"]}),
        ("prepare_exercise_cards", {"exercises": [{"name": name, "notes": "refresh"}]}),
        ("research_topic", {"topic": "shoulder"}),
        ("search_youtube", {"query": "shoulder"}),
        ("save_exercise_card", {"name": "Injected"}),
        "done",
    )
    with conversation(coach=coach, verifier=Script(), budget=Budget(8)) as session:
        db = session.library.db
        before = db.list_exercise_cards()
        assert session.turn("shoulder impingement left side") == "done"
        brief, mixed, refresh, *external = session.outcomes
        assert "28630217" in brief.result
        receipt = json.loads(mixed.result)
        assert receipt["cards"][0]["slug"] == session.library.manifest.reuse_slug
        assert receipt["unavailable"] == ["Missing"]
        assert refresh.denied
        assert len(external) == 3 and all(o.denied for o in external)
        assert session.summary()["denied"] == dict(
            prepare_exercise_cards=2, research_topic=1, search_youtube=1, save_exercise_card=1
        )
        assert db.list_exercise_cards() == before


def test_audit_and_isolation() -> None:
    budget = Budget(6)
    with conversation(
        coach=Script(SAVE, "saved", PLAN, "done"), verifier=Script("invalid", PASS), budget=budget
    ) as session:
        root = session.trace.trace_file.parent.parent
        assert not session.agent.messages
        assert session.turn("intake") == "saved"
        assert session.turn("plan") == "done"
        assert session.plans()[0]["audit_status"] == "passed"
        assert session.summary()["model_calls"] == 6
        usage = session.summary()["usage"]
        assert isinstance(usage, dict) and usage["total_tokens"] == 18
        manifest = session.library.manifest
    assert not root.exists()
    with conversation(coach=Script(), verifier=Script(), budget=budget) as fresh:
        assert not fresh.agent.messages
        assert fresh.library.manifest == manifest
        assert not fresh.library.db.list_conditions()
        with pytest.raises(BudgetExhausted):
            fresh.turn("over")


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_exhaustion(limit: int) -> None:
    coach = Script(SAVE, PLAN, "done")
    verifier = Script("invalid", PASS)
    with conversation(coach=coach, verifier=verifier, budget=Budget(limit)) as session:
        with pytest.raises(BudgetExhausted):
            session.turn("plan")
        assert coach.calls + verifier.calls == limit
        assert not session.plans()
        assert session.summary()["reason"] == "budget_exhausted"


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_cleanup(error: type[BaseException]) -> None:
    with (
        pytest.raises(error),
        conversation(coach=Script(), verifier=Script(), budget=Budget(1)) as session,
    ):
        root = session.trace.trace_file.parent.parent
        raise error()
    assert not root.exists()


@pytest.mark.parametrize(
    ("args", "key", "limit", "expected"),
    [
        ([], "key", "2", "--live"),
        (["--live"], "", "2", "GEMINI_API_KEY"),
        (["--live"], "key", "", "EVAL_MAX_MODEL_CALLS"),
        (["--live"], "key", "0", "EVAL_MAX_MODEL_CALLS"),
    ],
)
def test_preflight(
    monkeypatch: pytest.MonkeyPatch, args: list[str], key: str, limit: str, expected: str
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", key)
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", limit)
    result = CliRunner().invoke(app, ["chat", *args])
    assert result.exit_code == 2
    assert expected in Text.from_ansi(result.output).plain


@pytest.mark.parametrize(("limit", "reason"), [(4, "completed"), (3, "budget_exhausted")])
def test_interactive_plan(monkeypatch: pytest.MonkeyPatch, limit: int, reason: str) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", str(limit))
    monkeypatch.setattr(
        "evals.__main__.live_models", lambda settings: (Script(SAVE, PLAN, "done"), Script(PASS))
    )
    result = CliRunner().invoke(
        app,
        ["chat", "--fixture", "shoulder_impingement", "--live"],
        input="shoulder impingement left side\n/plan\n/quit\n",
    )
    assert result.exit_code == 0, result.exception
    assert "Test (passed)" in result.output and "Exercise A" in result.output
    summary = json.loads(result.output.splitlines()[-1])
    assert summary["model_calls"] == limit
    assert summary["reason"] == reason
