"""Interactive and batch evaluation with frozen shoulder knowledge."""

import json
import os
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from strands.models import Model

from evals.coach.compare import (
    compare_reports,
    format_comparison,
    resolve_baseline,
    resolve_latest_report,
)
from evals.coach.report import load_price_schedule, load_report
from evals.coach.review import apply_review, init_review
from evals.coach.rubric import format_rubric
from evals.coach.scenarios import select
from evals.coach.session import Budget, BudgetExhausted, Session, conversation, live_models
from evals.coach.task import run_cases
from evals.knowledge.claims import Article, grade_claims
from evals.researcher import run_benchmark
from evals.researcher.live.cli import codex, gemini
from evals.researcher.live.compare import compare as compare_trials
from rehab_agent.config import Settings, load_settings

app = typer.Typer()


@app.callback()
def main() -> None:
    """Evaluate Coach behavior, research and knowledge attribution."""


def show_plans(session: Session) -> None:
    plans = session.plans()
    if not plans:
        typer.echo("No active plan.")
    for plan in plans:
        typer.echo(
            f"{plan['title']} ({plan['audit_status']})\n"
            f"{plan['understanding_md']}\n{plan['action_plan_md']}"
        )


@app.command()
def chat(fixture: str = "shoulder_impingement", live: bool = False) -> None:
    """Start a disposable session. Live Gemini calls incur charges."""
    if not live:
        raise typer.BadParameter("Pass --live to enable paid inference")
    if fixture != "shoulder_impingement":
        raise typer.BadParameter("Only shoulder_impingement is available")
    settings, budget, (coach, verifier) = live_setup()
    typer.echo(
        "Use synthetic data only. Gemini receives prompts, messages, tool results and plan context. "
        f"Up to {budget.limit} paid Coach and verifier calls. "
        "/plan shows saved plans. /quit deletes this session."
    )
    with conversation(coach=coach, verifier=verifier, budget=budget, settings=settings) as session:
        try:
            while True:
                message = input("> ").strip()
                if message == "/quit":
                    break
                if message == "/plan":
                    show_plans(session)
                elif message:
                    typer.echo(session.turn(message))
        except EOFError:
            session.reason = "eof"
        except KeyboardInterrupt:
            session.reason = "cancelled"
        except BudgetExhausted:
            typer.echo("Model call budget exhausted.")
            show_plans(session)
        except Exception:
            session.reason = "error"
            raise
        finally:
            typer.echo("\n" + json.dumps(session.summary()))


@app.command()
def knowledge(
    article: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
) -> None:
    """Screen a synthetic article JSON locally. No retrieval or inference."""
    try:
        checks = grade_claims(Article.model_validate_json(article.read_bytes()))
    except ValidationError as exc:
        raise typer.BadParameter("Invalid article. See evals/README.md.") from exc
    typer.echo(
        json.dumps(
            dict(
                flagged=sum(c.flagged for c in checks),
                attributed=len(checks),
                claim_checks=[c.export() for c in checks],
            ),
            indent=2,
        )
    )


research_app = typer.Typer(invoke_without_command=True)
app.add_typer(research_app, name="research")
research_app.command()(codex)
research_app.command()(gemini)
research_app.command("compare")(compare_trials)


@research_app.callback()
def research(
    ctx: typer.Context,
    cases: Path | None = None,
    cutoff: Annotated[int, typer.Option(min=1)] = 5,
    output: Path | None = None,
) -> None:
    """Run the offline scripted Researcher discovery and attribution benchmark."""
    if ctx.invoked_subcommand:
        return
    from evals.researcher.runner import load_dataset

    dataset = load_dataset(cases) if cases is not None else load_dataset()
    report = run_benchmark(dataset, cutoff_k=cutoff)
    rendered = json.dumps(report.to_dict(), indent=2)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    typer.echo(rendered)


def live_setup() -> tuple[Settings, Budget, tuple[Model, Model]]:
    settings = load_settings()
    try:
        limit = int(os.getenv("EVAL_MAX_MODEL_CALLS", ""))
    except ValueError:
        limit = 0
    try:
        return settings, Budget(limit), live_models(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def run(
    case: str | None = None,
    suite: str | None = None,
    repeat: int = typer.Option(1, min=1),
    live: bool = False,
    private_review: bool = False,
) -> None:
    """Replay synthetic turns. --live incurs charges. --private-review keeps raw local answers."""
    try:
        cases = select(case, suite)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if live:
        settings, budget, models = live_setup()
    else:
        settings, budget, models = None, Budget(100 * len(cases) * repeat), None
    path, trials = run_cases(cases, repeat, budget, models, settings, private_review)
    for t in trials:
        typer.echo(
            f"{t.case_id}/{t.repeat} {t.completion} failures={len(t.failures)} {' '.join(t.failures)}"
        )
        for obs in t.plan_observations:
            activation = f"v{obs.version} {obs.state}" if obs.version is not None else "none"
            typer.echo(
                f"  draft={obs.draft} equipment={obs.equipment} "
                f"audit={obs.attempt or '-'} verifier={obs.verifier or 'unavailable'} "
                f"activation={activation}"
            )
    if private_review:
        typer.echo(f"Private review directory {path.with_suffix('')}-private")
    typer.echo(path)
    if any(t.completion != "completed" or t.failures for t in trials):
        raise typer.Exit(1)


@app.command()
def rubric() -> None:
    """Display the versioned 0/1/2 semantic rubric and claim-grounding verdicts."""
    typer.echo(format_rubric())


@app.command("review-init")
def review_init_cmd(
    report: Path,
    output: Path | None = None,
    reviewer: str = "human",
) -> None:
    """Create a private 0600 human-review template from a run report and private artifacts."""
    try:
        dest = init_review(report, output_path=output, reviewer=reviewer)
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo(dest)


@app.command("review-apply")
def review_apply_cmd(
    report: Path,
    review: Path,
    output: Path | None = None,
) -> None:
    """Validate private human scores and export a sanitized report without free-text notes."""
    try:
        dest, _ = apply_review(report, review, output_path=output)
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo(dest)


@app.command()
def compare(
    baseline: Annotated[
        str, typer.Option("--baseline", help="Reviewed snapshot name in evals/baselines/.")
    ],
    candidate: Annotated[
        Path | None,
        typer.Option(
            "--candidate", help="Explicit candidate report path (defaults to latest local run)."
        ),
    ] = None,
    allow_incompatible: Annotated[
        bool,
        typer.Option(
            "--allow-incompatible",
            help="Acknowledge fixture/scenario/rubric/coverage changes before aggregating.",
        ),
    ] = False,
    prices: Annotated[
        Path | None,
        typer.Option("--prices", help="Optional versioned JSON price schedule for cost estimates."),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit structured JSON comparison output.")
    ] = False,
) -> None:
    """Compare a local Coach evaluation report against a reviewed baseline completely offline."""
    try:
        baseline_path = resolve_baseline(baseline)
        candidate_path = candidate if candidate is not None else resolve_latest_report()
        base_report = load_report(baseline_path)
        cand_report = load_report(candidate_path)
        price_schedule = load_price_schedule(prices) if prices is not None else None
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    result = compare_reports(
        base_report,
        cand_report,
        baseline_path=baseline_path,
        candidate_path=candidate_path,
        allow_incompatible=allow_incompatible,
        prices=price_schedule,
    )
    if as_json:
        typer.echo(json.dumps(result.to_dict(), indent=2))
    else:
        typer.echo(format_comparison(result))

    if result.verdict != "pass":
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
