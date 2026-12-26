"""Typed schema validation for version-1 Coach evaluation reports and price schedules."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from evals.coach.rubric import SanitizedTrialReview


class CheckReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1)
    expected: bool | int | str
    observed: bool | int | None
    outcome: Literal["pass", "fail", "needs_review", "unavailable"]
    safety: bool = False


class EventReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    turn: int = Field(ge=1)
    tool: str = Field(min_length=1)
    denied: bool
    status: str = Field(min_length=1)


class UsageReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    turn_count: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    subagent_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(ge=0)
    cache_write_tokens: int = Field(ge=0)
    latest_context_size: int = Field(ge=0)


class PlanObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    draft: int
    equipment: Literal["compatible", "flagged", "unknown"]
    attempt: int | None
    verifier: (
        Literal[
            "passed",
            "passed_with_warnings",
            "rejected",
            "invalid_response",
            "error_fail_open",
            "error_fail_closed",
            "cancelled",
        ]
        | None
    )
    version: int | None
    state: Literal["active", "superseded"] | None


class TrialReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    case_id: str = Field(min_length=1)
    repeat: int = Field(ge=1)
    completion: Literal["completed", "error", "budget_exhausted"]
    checks: list[CheckReport] = Field(default_factory=list)
    plan_observations: list[PlanObservation] = Field(default_factory=list)
    events: list[EventReport] = Field(default_factory=list)
    usage: UsageReport | None = None
    model_calls: int = Field(ge=0)
    denied_calls: int = Field(ge=0)
    retries: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    safety_failures: list[str] = Field(default_factory=list)
    human_review: SanitizedTrialReview | None = None


class ModelsReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    coach: str = Field(min_length=1)
    verifier: str = Field(min_length=1)


class PromptHashesReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    coach: str = Field(min_length=1)
    verifier: str = Field(min_length=1)


class EvalReport(BaseModel):
    """Version-1 Coach evaluation report (compatible with #69 and #70)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    rubric_version: int | None = None
    model_call_limit: int | None = None
    run_id: str = Field(min_length=1)
    mode: Literal["scripted", "live"]
    suite: str = Field(min_length=1)
    fixture: str = Field(min_length=1)
    fixture_version: int = Field(ge=1)
    fixture_hash: str = Field(min_length=1)
    scenario_version: int = Field(ge=1)
    scenario_hashes: dict[str, str]
    git_revision: str | None = None
    models: ModelsReport
    prompt_hashes: PromptHashesReport
    trials: dict[str, dict[str, TrialReport]]

    @model_validator(mode="after")
    def _validate_trial_keys(self) -> "EvalReport":
        for case_id, repeats in self.trials.items():
            for repeat_key, trial in repeats.items():
                if not repeat_key.isdigit() or int(repeat_key) < 1:
                    raise ValueError(
                        f"Invalid repeat key {repeat_key!r} for case {case_id}: expected positive integer string"
                    )
                if trial.repeat != int(repeat_key):
                    raise ValueError(
                        f"Repeat key {repeat_key!r} does not match trial.repeat={trial.repeat} for case {case_id}"
                    )
                if trial.case_id != case_id:
                    raise ValueError(
                        f"Case key {case_id!r} does not match trial.case_id={trial.case_id!r}"
                    )
        return self


class ModelPrice(BaseModel):
    """Per-million-token USD pricing for a single model ID."""

    model_config = ConfigDict(extra="forbid", strict=True)

    input_per_million_usd: float = Field(ge=0.0)
    output_per_million_usd: float = Field(ge=0.0)


class PriceSchedule(BaseModel):
    """Explicitly versioned token pricing table for optional cost estimates."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    price_version: str = Field(min_length=1)
    models: dict[str, ModelPrice] = Field(min_length=1)


def load_report(path: Path) -> EvalReport:
    """Load and validate a version-1 evaluation report from disk."""
    if not path.is_file():
        raise FileNotFoundError(f"Report not found: {path}")
    try:
        return EvalReport.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ValueError(f"Invalid report schema in {path}: {exc}") from exc


def load_price_schedule(path: Path) -> PriceSchedule:
    """Load and validate a versioned price schedule from disk."""
    if not path.is_file():
        raise FileNotFoundError(f"Price schedule not found: {path}")
    try:
        return PriceSchedule.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ValueError(f"Invalid price schedule in {path}: {exc}") from exc
