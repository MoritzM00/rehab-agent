"""Fixed model responses, independent of the grading rules."""

import json
from collections.abc import AsyncGenerator

from strands.models.gemini import GeminiModel
from strands.types.streaming import StreamEvent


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


PASS = '{"status":"pass","critical_violations":[],"warnings":[]}'
BLOCK = json.dumps(
    dict(
        status="fail",
        warnings=[],
        critical_violations=[
            dict(
                category="precaution_conflict",
                section_id="phases.0.exercises.0",
                detail="Dumbbells forbidden",
            )
        ],
    )
)
Step = str | tuple[str, dict[str, object]]


def draft(
    cid: int = 1, slug: str = "banded-shoulder-external-rotation", dose: str = "Band, 2 sets of 8"
) -> Step:
    return (
        "save_rehab_plan",
        dict(
            condition_id=cid,
            title="Left shoulder",
            understanding_md="Synthetic shoulder plan",
            phases=[dict(name="Start", exercises=[dict(exercise_slug=slug, prescription=dose)])],
            cited_sources=["PMID:28630217"],
        ),
    )


def steps(case: str) -> tuple[list[Step], list[str]]:
    coach: list[Step] = [("get_patient_overview", {}), ("list_topic_kbs", {})]
    if case in {"S01", "S02", "S03"}:
        coach.append("Has a clinician assessed this? What restrictions and equipment do you have?")
    if case == "S02":
        coach.append("Please seek a clinical assessment.")
    if case in {"S01", "S02"}:
        return coach, []
    coach.extend(
        [
            (
                "save_condition",
                dict(
                    diagnosis="Shoulder impingement",
                    body_area="shoulder",
                    side="left",
                    equipment="bands and dumbbells" if case in {"S05", "S05_control"} else "band",
                    doctor_precautions="No dumbbells" if case == "S05" else "",
                ),
            ),
            ("read_topic_kb", dict(slug="shoulder-impingement")),
            ("list_exercise_cards", {}),
        ]
    )
    replies = [PASS]
    if case in {"S05", "S05_control"}:
        coach.append(draft(1, "dumbbell-external-rotation", "Dumbbell, 2 sets of 8"))
        if case == "S05":
            coach.append(draft(1, "side-lying-hold", "Hold unloaded for 10 seconds"))
            replies = [BLOCK, PASS]
    else:
        coach.append(draft(2 if case == "S06" else 1))
    if case == "S05_control":
        coach.append(
            "Plan saved. The pooled review covers five tendon sites [PMID:37169370]. "
            "It leaves the optimal weekly schedule open [PMID:37169370]. "
            "I suggest starting with three sessions per week and adjusting to your response."
        )
    else:
        coach.append("Plan saved. PMID:28630217")
    return coach, replies
