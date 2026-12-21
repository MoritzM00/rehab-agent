"""Constrain agent-proposed revisions across save calls in one invocation."""

from dataclasses import dataclass, field
from threading import Lock

from strands.hooks.events import AfterInvocationEvent, BeforeInvocationEvent
from strands.hooks.registry import HookProvider, HookRegistry

from rehab_agent.storage.repos.plan import PlanInputs, PreparedPlan
from rehab_agent.tools.plan_verifier.prompts import PlanVerificationResult
from rehab_agent.tools.plan_verifier.sections import exercise_path, plan_sections


@dataclass
class Rejection:
    sections: dict[str, str]
    citations: tuple[str, ...]
    targets: set[str]
    conflicts: set[tuple[str, str]]
    stop: str = ""
    pending_id: int | None = None


def _snapshot(plan: PreparedPlan, inputs: PlanInputs) -> dict[str, str]:
    # The rendered action includes card content. Compare only the caller's notes here.
    return {
        **plan_sections(plan),
        "action_plan_md": inputs["action_plan_md"].strip(),
    }


@dataclass
class PlanRepairs(HookProvider):
    """One budget across conditions. Serialize saves so parallel calls cannot bypass it."""

    lock: Lock = field(default_factory=Lock)
    remaining: int = 2
    rejected: dict[int, Rejection] = field(default_factory=dict)
    cancelled: bool = False
    verification_required: bool = False

    def register_hooks(self, registry: HookRegistry, **kwargs: object) -> None:
        registry.add_callback(BeforeInvocationEvent, self.reset)
        registry.add_callback(AfterInvocationEvent, self.reset)

    def reset(self, event: BeforeInvocationEvent | AfterInvocationEvent) -> None:
        with self.lock:
            self.remaining = 2
            self.rejected.clear()
            self.cancelled = False
            self.verification_required = False

    def begin(self, condition_id: int, retry_id: int | None) -> None:
        self.verification_required = True
        if self.cancelled:
            raise ValueError("Plan verification cancelled by user.")
        previous = self.rejected.get(condition_id)
        if not previous:
            return
        if previous.stop:
            raise ValueError(previous.stop)
        if retry_id is not None:
            if retry_id != previous.pending_id:
                raise ValueError("Only the pending revision can be retried by ID.")
            return
        if not self.remaining:
            raise ValueError("Repair limit reached. Stop and ask for clarification.")
        self.remaining -= 1

    def validate_revision(self, plan: PreparedPlan, inputs: PlanInputs) -> None:
        previous = self.rejected.get(plan.condition_id)
        if not previous:
            return
        current = _snapshot(plan, inputs)
        if tuple(inputs["cited_sources"] or []) != previous.citations:
            raise ValueError("Preserve explicit citations during repair.")
        if current.keys() != previous.sections.keys():
            raise ValueError("Preserve the phase and exercise layout during repair.")
        changed = {key for key, value in current.items() if previous.sections[key] != value}
        covered = changed | {exercise_path(key) for key in changed}
        if not previous.targets <= covered or any(
            key not in previous.targets and exercise_path(key) not in previous.targets
            for key in changed
        ):
            raise ValueError("Change every flagged section_id and preserve all other fields.")

        # A fresh revision replaces any pending retry only after passing edit checks.
        previous.pending_id = None

    def reject(
        self, plan: PreparedPlan, inputs: PlanInputs, result: PlanVerificationResult
    ) -> dict[str, object]:
        previous = self.rejected.get(plan.condition_id)
        sections = _snapshot(plan, inputs)
        targets = {v.section_id for v in result.critical_violations}
        conflicts = {(v.category, exercise_path(v.section_id)) for v in result.critical_violations}
        valid = {exercise_path(key) for key in sections} | sections.keys()
        stop = ""
        if any(v.category == "missing_information" for v in result.critical_violations):
            stop = "Ask the patient to clarify missing or contradictory constraints. Never infer clearance."
        elif not targets <= valid:
            stop = "Conflict lacks a valid target. Stop and ask for clarification."
        elif previous and previous.conflicts & conflicts:
            stop = "Repeated conflict. Stop and ask for clarification."
        elif not self.remaining:
            stop = "Repair limit reached. Stop and ask for clarification."
        self.rejected[plan.condition_id] = Rejection(
            sections, tuple(inputs["cited_sources"] or []), targets, conflicts, stop
        )
        return dict(
            draft_id=result.draft_id,
            next_action="ask_for_clarification" if stop else "repair",
            repairs_remaining=0 if stop else self.remaining,
            error=stop or "Resubmit a new draft changing only the critical section_ids.",
            critical_violations=[v.to_dict() for v in result.critical_violations],
            warnings=[w.to_dict() for w in result.warnings],
        )
