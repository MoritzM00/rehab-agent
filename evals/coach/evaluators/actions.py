"""Evaluate tool use from sanitized events after the temporary database closes."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic_evals.evaluators import Evaluator, EvaluatorContext

if TYPE_CHECKING:
    from evals.coach.task import Trial


@dataclass(frozen=True)
class Actions:
    required: tuple[str, ...]
    forbidden: tuple[str, ...]


class ToolUse(Evaluator[tuple[str, int], "Trial", list[Actions]]):
    def evaluate(
        self, ctx: EvaluatorContext[tuple[str, int], "Trial", list[Actions]]
    ) -> dict[str, bool | int]:
        if ctx.metadata is None:
            raise ValueError("Missing turn expectations")
        checks: dict[str, bool | int] = {}
        for n, actions in enumerate(ctx.metadata[: ctx.output.completed_turns], 1):
            events = [event for event in ctx.output.events if event["turn"] == n]
            for tool in actions.required:
                checks[f"turn{n}.require.{tool}"] = any(
                    event["tool"] == tool and event["status"] in ("ok", "empty", "saved")
                    for event in events
                )
            for tool in actions.forbidden:
                checks[f"turn{n}.forbid.{tool}"] = sum(event["tool"] == tool for event in events)
        return checks
