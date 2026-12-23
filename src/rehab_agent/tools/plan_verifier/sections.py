"""Stable tool-input paths for one fixed plan layout."""

from rehab_agent.storage.repos.plan import PreparedPlan


def plan_sections(plan: PreparedPlan) -> dict[str, str]:
    sections = {"title": plan.title, "understanding_md": plan.understanding_md}
    for i, phase in enumerate(plan.phases):
        prefix = f"phases.{i}"
        sections[f"{prefix}.name"] = phase["name"]
        sections[f"{prefix}.goal"] = phase["goal"]
        if "phase_id" in phase:
            sections[f"{prefix}.phase_id"] = phase["phase_id"]
        for j, exercise in enumerate(phase["exercises"]):
            for key, value in exercise.items():
                if key == "prescription" and "dose" in exercise:
                    continue  # Generated display text changes with dose, never edited separately.
                sections[f"{prefix}.exercises.{j}.{key}"] = str(value)
    return sections


def exercise_path(path: str) -> str:
    return ".".join(path.split(".")[:4]) if ".exercises." in path else path
