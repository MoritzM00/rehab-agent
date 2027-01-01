"""Offline checks for live trial boundaries."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from evals.__main__ import app
from evals.researcher.live.codex import run_codex
from evals.researcher.live.gemini import Meter, run_gemini
from evals.researcher.live.trial import QUESTIONS, TOPICS
from rehab_agent.config import Settings

LOGIN = subprocess.CompletedProcess([], 0, "", "Logged in using ChatGPT")


def test_codex_trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("CODEX_API_KEY", "fake")
    events = [
        {"type": "item.completed", "item": {"type": "web_search"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "# Review"}},
        {"type": "turn.completed", "usage": {"input_tokens": 42}},
    ]
    response = subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, events)), "")
    with patch("subprocess.run", side_effect=[LOGIN, response]) as call:
        result = CliRunner().invoke(
            app, ["research", "codex", "--topic", TOPICS[0], "--output", str(tmp_path), "--live"]
        )
    assert result.exit_code == 0, result.output
    args = call.call_args
    assert args.args[0][:2] == ["codex", "exec"]
    assert "read-only" in args.args[0] and "live" in args.args[0]
    assert not {"OPENAI_API_KEY", "CODEX_API_KEY"} & args.kwargs["env"].keys()
    assert QUESTIONS in args.kwargs["input"]
    assert not Path(args.kwargs["cwd"]).exists()
    (directory,) = tmp_path.iterdir()
    assert directory.stat().st_mode & 0o777 == 0o700
    for path in directory.iterdir():
        assert path.stat().st_mode & 0o777 == 0o600
    assert (directory / "report.md").read_text() == "# Review\n"
    assert json.loads((directory / "trial.json").read_text())["usage"] == {"input_tokens": 42}


@pytest.mark.parametrize(
    "args",
    [
        ["codex", "--topic", TOPICS[0]],
        ["codex", "--topic", "unapproved", "--live"],
        ["gemini", "--topic", TOPICS[0], "--live"],
    ],
)
def test_fail_closed(args: list[str]) -> None:
    with patch("subprocess.run") as call, patch("evals.researcher.live.cli.run_gemini") as pipeline:
        assert CliRunner().invoke(app, ["research", *args]).exit_code == 2
        call.assert_not_called()
        pipeline.assert_not_called()


def test_no_paid_fallback(tmp_path: Path) -> None:
    with patch(
        "subprocess.run", return_value=subprocess.CompletedProcess([], 0, "API key", "")
    ) as call:
        trial = run_codex(tmp_path, TOPICS[0], "model", 30)
    assert call.call_count == 1
    assert trial.info["status"] == "chatgpt_login_required"


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (subprocess.TimeoutExpired("codex", 1), "timeout"),
        (subprocess.CompletedProcess([], 1, "", "private"), "cli_error"),
        (subprocess.CompletedProcess([], 0, "broken", ""), "invalid_events"),
    ],
)
def test_codex_failure(tmp_path: Path, failure: object, status: str) -> None:
    with patch("subprocess.run", side_effect=[LOGIN, failure]):
        trial = run_codex(tmp_path, TOPICS[0], "m", 1)
    assert trial.info["status"] == status
    assert "private" not in (trial.path / "trial.json").read_text()
    assert not (trial.path / "report.md").exists()


def test_meter() -> None:
    meter = Meter(1)
    meter.reserve("extract")["usage"] = {"input_tokens": 12, "output_tokens": 2, "total_tokens": 14}
    with pytest.raises(RuntimeError):
        meter.reserve("synthesis")
    assert meter.exhausted and meter.totals() == {
        "input_tokens": 12,
        "output_tokens": 2,
        "total_tokens": 14,
    }


def test_gemini_isolated(tmp_path: Path) -> None:
    settings = Settings("secret-value", "model", tmp_path / "real")
    with patch(
        "evals.researcher.live.gemini.run_research_pipeline",
        return_value='{"status":"error","error":"secret-value"}',
    ) as run:
        trial = run_gemini(tmp_path, TOPICS[0], settings, 2)
    assert trial.info["status"] == "pipeline_error"
    assert not settings.data_dir.exists()
    assert not run.call_args.kwargs["settings"].data_dir.exists()
    assert run.call_args.kwargs["clinical_questions"] == QUESTIONS
    assert "secret-value" not in (trial.path / "pipeline.json").read_text()


def test_incomplete_meter_does_not_report_partial_cost() -> None:
    meter = Meter(2)
    meter.reserve("extract")["usage"] = {"input_tokens": 42}
    meter.reserve("synthesis")
    assert meter.totals() is None


def test_partial_turn_is_not_a_report(tmp_path: Path) -> None:
    event = json.dumps(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Searching"}}
    )
    with patch(
        "subprocess.run", side_effect=[LOGIN, subprocess.CompletedProcess([], 0, event, "")]
    ):
        trial = run_codex(tmp_path, TOPICS[0], "model", 30)
    assert trial.info["status"] == "cli_error"
    assert not (trial.path / "report.md").exists()


def test_compare(tmp_path: Path) -> None:
    from evals.researcher.live.trial import Trial

    first = Trial(tmp_path, TOPICS[0], "codex", "m")
    second = Trial(tmp_path, TOPICS[0], "gemini", "n")
    first.info.update(status="completed", usage={"input_tokens": 1234})
    first.save()
    args = ["research", "compare", str(first.path), str(second.path)]
    result = CliRunner().invoke(app, args)
    assert (
        result.exit_code == 0 and "1234" in result.output and "Existing Researcher" in result.output
    )
    second.info["questions"] = "Other"
    second.save()
    assert CliRunner().invoke(app, args).exit_code == 2


def test_checkpoint_retains_usage_before_interruption(tmp_path: Path) -> None:
    from evals.researcher.live.trial import Trial

    trial = Trial(tmp_path, TOPICS[0], "gemini", "m")
    meter = Meter(2, trial)
    entry = meter.reserve("plan_queries")
    meter.record(entry, {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
    meter.reserve("triage_sources")
    calls = json.loads((trial.path / "trial.json").read_text())["calls"]
    assert calls[0]["usage"]["total_tokens"] == 15
    assert calls[1]["usage"] is None
