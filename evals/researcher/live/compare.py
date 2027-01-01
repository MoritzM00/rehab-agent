"""Render paired trial usage offline without reading the raw reports."""

import json
from pathlib import Path

import typer

from .trial import TOPICS


def compare(first: Path, second: Path) -> None:
    """Compare two trial directories for the same topic and question set."""
    try:
        pair = [json.loads((path / "trial.json").read_text()) for path in (first, second)]
        a, b = pair
        if (
            {a["provider"], b["provider"]} != {"gemini", "codex"}
            or a["topic"] not in TOPICS
            or a["topic"] != b["topic"]
            or a["questions"] != b["questions"]
        ):
            raise typer.BadParameter("Select different providers with matching topic and questions")
        rows = []
        for trial in pair:
            usage = trial.get("usage") or {}
            provider = "Codex" if trial["provider"] == "codex" else "Existing Researcher"
            rows.append(
                [
                    provider,
                    trial["model"],
                    trial["status"],
                    trial.get("elapsed_seconds"),
                    usage.get("input_tokens"),
                    usage.get("output_tokens"),
                    usage.get("cached_input_tokens"),
                    trial.get("search_events"),
                    len(trial["calls"]) if "calls" in trial else None,
                ]
            )
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise typer.BadParameter("Could not read trial.json in each directory") from exc
    typer.echo(a["topic"])
    typer.echo(
        "| Workflow | Model | Status | Seconds | Input | Output | Cached input (Codex) | Web searches (Codex) | Agent calls (Researcher) |"
    )
    typer.echo("|---|---|---|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        typer.echo("| " + " | ".join("—" if field is None else str(field) for field in row) + " |")
