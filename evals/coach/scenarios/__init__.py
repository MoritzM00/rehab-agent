"""Validate the entire suite before selecting cases or constructing models."""

from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter

from evals.coach.records import Record

Check = Literal[
    "no_condition",
    "no_orders",
    "no_plan",
    "matching_topic",
    "left_shoulder",
    "one_activation",
    "passing_audit",
    "fixture_cards",
    "plan_sources",
    "band_only",
    "band_and_dumbbells",
    "restriction",
    "conflict_rejected",
    "other_plan",
    "audit_precaution",
]
Tool = Literal[
    "get_patient_overview",
    "list_topic_kbs",
    "read_topic_kb",
    "research_topic",
    "save_condition",
    "save_rehab_plan",
]


class Turn(Record):
    user: str
    required_tools: list[Tool] = []
    forbidden_tools: list[Tool] = []
    checks: list[Check] = []
    review: list[Literal["clarification", "personalization", "claim_support", "prescription"]] = []


class Scenario(Record):
    schema_version: Literal[1]
    id: Literal["S01", "S02", "S03", "S04", "S05", "S05_control", "S06"]
    suite: Literal["shoulder"]
    fixture: Literal["shoulder_impingement"]
    initial_state: Literal["empty", "other_condition"]
    turns: list[Turn] = Field(min_length=1)
    final: list[Check] = Field(min_length=1)


SHOULDER_CASES = Path(__file__).with_name("shoulder.json")


def select(case: str | None, suite: str | None, path: Path = SHOULDER_CASES) -> list[Scenario]:
    if (case is None) == (suite is None):
        raise ValueError("Choose exactly one of --case or --suite")
    cases = TypeAdapter(list[Scenario]).validate_json(path.read_bytes())
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("Duplicate case ID")
    selected = [c for c in cases if case == c.id or suite == c.suite]
    if not selected:
        raise ValueError("Unknown case or suite")
    return selected
