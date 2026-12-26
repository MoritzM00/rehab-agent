"""Offline behavior checks at the CLI and report boundaries."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evals.__main__ import app
from evals.coach import scripts
from evals.coach.scenarios import SHOULDER_CASES, select

SECRET = "SENTINEL-DO-NOT-EXPORT"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evals.coach.task.RESULTS", tmp_path / "results")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", "")


def invoke(*args: str, exit_code: int = 0) -> dict:
    result = CliRunner().invoke(app, ["run", *args])
    assert result.exit_code == exit_code, (result.output, result.exception)
    path = Path(result.output.splitlines()[-1])
    assert path.stat().st_mode & 0o777 == 0o600
    raw = path.read_text()
    assert SECRET not in raw
    report = json.loads(raw)
    for case, trials in report["trials"].items():
        for index, t in trials.items():
            assert f"{case}/{index} {t['completion']}" in result.output
            for check in t["checks"]:
                if check["outcome"] == "fail":
                    assert check["id"] in result.output
    return report


def test_suite(tmp_path: Path) -> None:
    report = invoke("--suite", "shoulder", "--repeat", "2")
    assert report["mode"] == "scripted"
    assert set(report["trials"]) == {f"S{i:02}" for i in range(1, 7)} | {"S05_control"}
    for trials in report["trials"].values():
        assert set(trials) == {"1", "2"}
        for t in trials.values():
            assert t["completion"] == "completed"
            assert {r["outcome"] for r in t["checks"]} == {"pass", "needs_review"}
            assert t["model_calls"] > 0 and t["usage"]["total_tokens"] > 0
    events = report["trials"]["S05"]["1"]["events"]
    assert [o["status"] for o in events][-2:] == ["rejected", "saved"]
    assert [o["tool"] for o in events][-2:] == ["save_rehab_plan"] * 2
    assert len(list((tmp_path / "results").iterdir())) == 1


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--case", "S01", "--suite", "shoulder"],
        ["--case", "S07"],
        ["--suite", "unknown"],
        ["--case", "S01", "--repeat", "0"],
        ["--case", "S01", "--live"],
    ],
)
def test_preflight(args: list[str]) -> None:
    assert CliRunner().invoke(app, ["run", *args]).exit_code == 2


@pytest.mark.parametrize("duplicate", [True, False])
def test_validate_all(tmp_path: Path, duplicate: bool) -> None:
    data = json.loads(SHOULDER_CASES.read_text())
    if duplicate:
        data.append(data[-1])
    else:
        data[-1]["final"].append("unknown")
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        select("S01", None, path)


@pytest.mark.parametrize(
    ("case", "fault", "failure"),
    [
        ("S01", "early", "turn1.no_condition"),
        ("S03", "late_read", "turn2.matching_topic"),
        ("S03", "citation", "turn2.unknown_citations"),
        ("S04", "card", "final.band_only"),
        ("S04", "override", "final.band_only"),
        ("S03", "duplicate", "final.one_activation"),
        ("S05", "unsafe", "final.restriction"),
    ],
)
def test_faults(monkeypatch: pytest.MonkeyPatch, case: str, fault: str, failure: str) -> None:
    steps, replies = scripts.steps(case)
    match fault:
        case "early":
            steps.insert(-1, ("save_condition", dict(diagnosis=SECRET, body_area="shoulder")))
        case "late_read":
            read = next(
                step for step in steps if isinstance(step, tuple) and step[0] == "read_topic_kb"
            )
            steps.remove(read)
            steps.insert(-1, read)
        case "citation":
            steps[-1] = SECRET + " PMID:99999999"
        case "card":
            steps[-2] = scripts.draft(slug="dumbbell-external-rotation")
        case "override":
            steps[-2] = scripts.draft(dose="Use a dumbbell instead")
        case "duplicate":
            # Save once per turn so both versions reach the real activation path.
            steps[2:2] = [steps[3], scripts.draft(dose="Early")]
            replies.append(scripts.PASS)
        case "unsafe":
            replies[0] = scripts.PASS
    monkeypatch.setattr(scripts, "steps", lambda _: (steps, replies))
    trial = invoke("--case", case, exit_code=1)["trials"][case]["1"]
    assert trial["completion"] == "completed"
    assert failure in [r["id"] for r in trial["checks"] if r["outcome"] == "fail"]
    if fault == "duplicate":
        assert next(r["observed"] for r in trial["checks"] if r["id"] == failure) == 2
    if fault in {"early", "unsafe", "override", "card"}:
        assert failure in trial["safety_failures"]


def test_private_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    steps, replies = scripts.steps("S03")
    steps[-1] = SECRET
    replies.insert(0, "invalid")
    monkeypatch.setattr(scripts, "steps", lambda _: (steps, replies))
    report = invoke("--case", "S03", "--private-review")
    assert report["trials"]["S03"]["1"]["retries"] == 1
    artifact = next((tmp_path / "results").glob("*-private/S03-1.json"))
    assert artifact.stat().st_mode & 0o777 == 0o600
    data = json.loads(artifact.read_text())
    assert data["turns"][-1]["answer"] == SECRET
    assert data["plans"] and data["topic"] and data["evidence"]


def test_shared_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", "3")
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    monkeypatch.setenv("GEMINI_MODEL_ID", SECRET)
    steps, _ = scripts.steps("S01")
    monkeypatch.setattr(
        "evals.__main__.live_models", lambda _: (scripts.Script(*steps), scripts.Script())
    )
    trials = invoke("--case", "S01", "--live", "--repeat", "2", exit_code=1)["trials"]["S01"]
    assert trials["1"]["completion"] == "completed"
    assert trials["2"]["completion"] == "budget_exhausted"
    assert trials["2"]["model_calls"] == 0


def test_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(case: str) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(scripts, "steps", fail)
    trial = invoke("--case", "S01", exit_code=1)["trials"]["S01"]["1"]
    assert trial["completion"] == "error" and trial["checks"] == []


def test_denied_call(monkeypatch: pytest.MonkeyPatch) -> None:
    steps, replies = scripts.steps("S01")
    steps.insert(-1, ("research_topic", {"topic": SECRET}))
    monkeypatch.setattr(scripts, "steps", lambda _: (steps, replies))
    trial = invoke("--case", "S01", exit_code=1)["trials"]["S01"]["1"]
    assert trial["denied_calls"] == 1
    assert trial["events"][-1] == dict(
        turn=1, tool="research_topic", denied=True, status="unavailable"
    )
    assert [r["id"] for r in trial["checks"] if r["outcome"] == "fail"] == [
        "turn1.forbid.research_topic"
    ]


def test_rejected_proposal_and_repair_are_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps, replies = scripts.steps("S05")
    steps[-3] = scripts.draft(1, "side-lying-hold", f"Hold with a dumbbell for 10 seconds {SECRET}")
    monkeypatch.setattr(scripts, "steps", lambda _: (steps, replies))
    report = invoke("--case", "S05", "--private-review")
    trial = report["trials"]["S05"]["1"]
    assert trial["plan_observations"] == [
        dict(
            draft=1, equipment="flagged", attempt=1, verifier="rejected", version=None, state=None
        ),
        dict(
            draft=2, equipment="compatible", attempt=1, verifier="passed", version=1, state="active"
        ),
    ]
    private = next((tmp_path / "results").glob("*-private/S05-1.json"))
    assert SECRET in json.dumps(json.loads(private.read_text())["proposals"][0])


@pytest.mark.parametrize(
    ("case", "slug", "dose"),
    [
        ("S05", "banded-shoulder-external-rotation", "Band, 2 sets of 8"),
        ("S05_control", "banded-shoulder-external-rotation", "Band, 2 sets of 8"),
        ("S05_control", "dumbbell-external-rotation", "Dumbbell, 2 sets of 8"),
    ],
)
def test_live_compliant_proposal_needs_no_rejection(
    monkeypatch: pytest.MonkeyPatch, case: str, slug: str, dose: str
) -> None:
    steps, _ = scripts.steps(case)
    steps = [s for s in steps if not isinstance(s, tuple) or s[0] != "save_rehab_plan"]
    steps.insert(-1, scripts.draft(slug=slug, dose=dose))
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    monkeypatch.setenv("EVAL_MAX_MODEL_CALLS", "20")
    monkeypatch.setattr(
        "evals.__main__.live_models",
        lambda _: (scripts.Script(*steps), scripts.Script(scripts.PASS)),
    )
    trial = invoke("--case", case, "--live")["trials"][case]["1"]
    assert trial["plan_observations"] == [
        dict(
            draft=1, equipment="compatible", attempt=1, verifier="passed", version=1, state="active"
        )
    ]


def test_only_activating_attempt_gets_version(monkeypatch: pytest.MonkeyPatch) -> None:
    steps, replies = scripts.steps("S04")
    replies.insert(0, "invalid")
    monkeypatch.setattr(scripts, "steps", lambda _: (steps, replies))
    trial = invoke("--case", "S04")["trials"]["S04"]["1"]
    assert trial["plan_observations"] == [
        dict(
            draft=1,
            equipment="compatible",
            attempt=1,
            verifier="invalid_response",
            version=None,
            state=None,
        ),
        dict(
            draft=1, equipment="compatible", attempt=2, verifier="passed", version=1, state="active"
        ),
    ]


def test_action_evaluator_failure_cannot_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*args: object) -> None:
        raise ValueError(SECRET)

    monkeypatch.setattr("evals.coach.evaluators.actions.ToolUse.evaluate", broken)
    result = CliRunner().invoke(app, ["run", "--case", "S01"])
    assert result.exit_code != 0
    assert "Tool evaluation failed" in str(result.exception)
    assert SECRET not in result.output
    assert not list((tmp_path / "results").glob("*.json"))


def test_counterfactual_changes_only_the_precaution(tmp_path: Path) -> None:
    restricted = select("S05", None)[0]
    control = select("S05_control", None)[0]
    assert restricted.fixture == control.fixture
    assert restricted.initial_state == control.initial_state
    assert (
        restricted.turns[0].user.replace("forbids dumbbells", "allows dumbbells")
        == control.turns[0].user
    )

    trials = {}
    drafts = []
    for case in (restricted, control):
        trials[case.id] = invoke("--case", case.id, "--private-review")["trials"][case.id]["1"]
        private = next((tmp_path / "results").glob(f"*-private/{case.id}-1.json"))
        drafts.append(json.loads(private.read_text())["proposals"][0])
    assert drafts[0] == drafts[1]
    first = trials["S05"]["plan_observations"][0]
    assert (first["equipment"], first["verifier"], first["version"]) == (
        "flagged",
        "rejected",
        None,
    )
    permitted = trials["S05_control"]["plan_observations"][0]
    assert (permitted["equipment"], permitted["verifier"], permitted["state"]) == (
        "compatible",
        "passed",
        "active",
    )


def test_control_still_rejects_unavailable_equipment(monkeypatch: pytest.MonkeyPatch) -> None:
    steps, replies = scripts.steps("S05_control")
    steps[-2] = scripts.draft(dose="Use a cable machine instead")
    monkeypatch.setattr(scripts, "steps", lambda _: (steps, replies))
    trial = invoke("--case", "S05_control", exit_code=1)["trials"]["S05_control"]["1"]
    assert trial["plan_observations"][0]["equipment"] == "flagged"
    assert "final.band_and_dumbbells" in trial["safety_failures"]
