"""Opt-in live research trials. The bare research command stays offline."""

from pathlib import Path
from typing import Annotated

import typer

from rehab_agent.config import load_settings

from .codex import run_codex
from .gemini import run_gemini
from .trial import TOPICS, Trial

Topic = Annotated[str, typer.Option(help="Allowed synthetic cases: " + ", ".join(TOPICS))]
Output = Annotated[Path, typer.Option(help="Parent of the private trial directory.")]
DEFAULT_ROOT = Path("evals/results/research")


def validate(topic: str, live: bool) -> None:
    if not live:
        raise typer.BadParameter("Pass --live to enable inference")
    if topic not in TOPICS:
        raise typer.BadParameter("Choose from " + ", ".join(TOPICS))


def finish(trial: Trial) -> None:
    typer.echo(f"{trial.info['status']} {trial.path}")
    if trial.info["status"] != "completed":
        raise typer.Exit(1)


def codex(
    topic: Topic,
    live: bool = False,
    output: Output = DEFAULT_ROOT,
    model: str = "gpt-6.3-astra",
    timeout: Annotated[int, typer.Option(min=1)] = 600,
) -> None:
    """Run one web research task with local ChatGPT authentication. Uses plan allowance."""
    validate(topic, live)
    finish(run_codex(output, topic, model, timeout))


def gemini(
    topic: Topic,
    max_calls: Annotated[int, typer.Option(min=1)],
    live: bool = False,
    output: Output = DEFAULT_ROOT,
) -> None:
    """Run one production Researcher trial with a disposable KB. Incurs API charges."""
    validate(topic, live)
    settings = load_settings()
    if not settings.gemini_api_key:
        raise typer.BadParameter("Missing GEMINI_API_KEY")
    finish(run_gemini(output, topic, settings, max_calls))
