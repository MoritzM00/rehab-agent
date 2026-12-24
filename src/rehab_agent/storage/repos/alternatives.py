"""Directed exercise relationships and read-only checks against one active prescription."""

import sqlite3
from collections import deque
from typing import TypedDict

from rehab_agent.storage.models import PROTECTIVE_CRITERIA
from rehab_agent.storage.repos.clinical import list_conditions_in_conn
from rehab_agent.storage.repos.plan import get_latest_plan_in_conn
from rehab_agent.utils.equipment import NO_EQUIPMENT_LABELS, equipment_set, missing_equipment
from rehab_agent.utils.identifiers import extract_citations_from_text

RELATIONSHIPS = ("progression", "regression", "equivalent", "equipment")
MAX_DEPTH = 3
MAX_EDGES = 32


class Traversal(TypedDict):
    candidates: list[dict[str, object]]
    withheld_reasons: list[str]
    limit_reached: bool


class AlternativeReview(Traversal):
    version: int
    prescription_id: str
    relationship: str
    audit_status: str
    review_required: bool


def _check_relationship(relationship: str) -> None:
    if relationship not in RELATIONSHIPS:
        raise ValueError(f"Choose one relationship from {', '.join(RELATIONSHIPS)}.")


def link_in_conn(
    conn: sqlite3.Connection, source_slug: str, target_slug: str, relationship: str, rationale: str
) -> None:
    """Require exact slugs. Alias resolution can be ambiguous across equipment variants."""
    _check_relationship(relationship)
    if source_slug == target_slug:
        raise ValueError("An exercise cannot link to itself.")
    if not rationale.strip() or extract_citations_from_text(
        rationale, include_youtube=True, include_pmcid=True
    ):
        raise ValueError("Give a general rationale. Keep citations on verified cards.")
    count = conn.execute(
        "SELECT COUNT(*) FROM exercise_cards WHERE slug IN (?, ?)", (source_slug, target_slug)
    ).fetchone()[0]
    if count != 2:
        raise ValueError("Both slugs must identify saved exercise cards.")
    cursor = conn.execute(
        """INSERT INTO exercise_edges(source_slug, target_slug, relationship, rationale)
        VALUES (?, ?, ?, ?) ON CONFLICT(source_slug, target_slug, relationship) DO NOTHING""",
        (source_slug, target_slug, relationship, rationale.strip()),
    )
    if not cursor.rowcount:
        raise ValueError("This directed relationship already exists.")


def _traverse(
    conn: sqlite3.Connection, source: str, relationship: str, available: set[str], depth: int
) -> Traversal:
    """Traverse only eligible paths of one relationship. Bound total rows as well as depth."""
    visited = {source}
    pending = deque([(source, 0)])
    candidates: list[dict[str, object]] = []
    withheld: set[str] = set()
    remaining = MAX_EDGES
    while pending and remaining:
        slug, distance = pending.popleft()
        rows = conn.execute(
            """SELECT c.slug,c.name,c.equipment,c.precautions,e.rationale
            FROM exercise_edges e JOIN exercise_cards c ON e.target_slug=c.slug
            WHERE e.source_slug=? AND e.relationship=? ORDER BY e.target_slug LIMIT ?""",
            (slug, relationship, remaining),
        )
        for row in rows:
            remaining -= 1
            target = str(row["slug"])
            if target in visited:
                continue
            visited.add(target)
            required = equipment_set(row["equipment"])
            if not required:
                withheld.add("Unknown equipment requirements.")
                continue
            required -= NO_EQUIPMENT_LABELS
            if missing_equipment(required, available):
                withheld.add("Required equipment unavailable.")
                continue
            if row["precautions"].strip():
                withheld.add("Review card precautions before substitution.")
                continue
            candidates.append(
                {
                    "source_slug": slug,
                    "target_slug": target,
                    "name": row["name"],
                    "rationale": row["rationale"],
                    "equipment": sorted(required),
                    "depth": distance + 1,
                }
            )
            if distance + 1 < depth:
                pending.append((target, distance + 1))
    return {
        "candidates": candidates,
        "withheld_reasons": sorted(withheld),
        "limit_reached": remaining == 0,
    }


def review_in_conn(
    conn: sqlite3.Connection,
    condition_id: int,
    version: int,
    prescription_id: str,
    relationship: str,
    depth: int,
) -> AlternativeReview:
    """Never infer compatibility from unstructured clinical text or assume clearance."""
    _check_relationship(relationship)
    if type(depth) is not int or not 1 <= depth <= MAX_DEPTH:
        raise ValueError(f"Depth must be between 1 and {MAX_DEPTH}.")
    conditions = list_conditions_in_conn(conn)
    condition = next((c for c in conditions if c["id"] == condition_id), None)
    plan = get_latest_plan_in_conn(conn, condition_id)
    if (
        not condition
        or not plan
        or plan["audit_status"] not in {"passed", "passed_with_warnings"}
        or plan["version"] != version
        or plan.get("phase_warnings")
    ):
        raise ValueError("Provide the current readable plan version for a non-resolved condition.")
    matches = [
        (phase, ex)
        for phase in plan["phases"]
        if phase.get("schema_version") == 2
        for ex in phase["exercises"]
        if ex.get("id") == prescription_id
    ]
    if len(matches) != 1:
        raise ValueError("Provide a unique structured prescription ID from the active plan.")
    phase, exercise = matches[0]
    if any(c["doctor_precautions"].strip() for c in conditions) or exercise.get("constraint_ids"):
        raise ValueError(
            "Review current doctor restrictions across conditions before substitution."
        )
    for criterion in phase.get("criteria", []):
        if criterion["requires_clearance"]:
            raise ValueError("Clinician clearance must be reviewed before substitution.")
        if (
            criterion["kind"] in PROTECTIVE_CRITERIA
            or criterion["kind"] == "entry"
            or (relationship == "progression" and criterion["kind"] == "exit")
        ):
            raise ValueError("Review phase criteria before substitution.")
    source = exercise["exercise_slug"]
    card = conn.execute("SELECT precautions FROM exercise_cards WHERE slug=?", (source,)).fetchone()
    if not card or card["precautions"].strip():
        raise ValueError("Review the original card and its precautions before substitution.")
    return {
        "version": version,
        "prescription_id": prescription_id,
        "relationship": relationship,
        "audit_status": plan["audit_status"],
        "review_required": True,
        **_traverse(conn, source, relationship, equipment_set(condition["equipment"]), depth),
    }
