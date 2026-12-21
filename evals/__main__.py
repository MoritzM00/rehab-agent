"""Interactive evaluation with frozen shoulder knowledge."""

import json
import os
from pathlib import Path

import typer

from evals.research import run_benchmark
from evals.session import Budget, BudgetExhausted, Session, conversation, live_models
from rehab_agent.config import load_settings

app = typer.Typer()


@app.callback()
def main() -> None:
    """Evaluate the Coach with synthetic patients."""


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
    settings = load_settings()
    try:
        limit = int(os.getenv("EVAL_MAX_MODEL_CALLS", ""))
    except ValueError:
        limit = 0
    try:
        budget = Budget(limit)
        coach, verifier = live_models(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    typer.echo(
        "Use synthetic data only. Gemini receives prompts, messages, tool results and plan context. "
        f"Up to {limit} paid Coach and verifier calls. "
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
def research(
    cases: Path | None = None,
    cutoff: int = 5,
    output: Path | None = None,
) -> None:
    """Run the offline scripted Researcher discovery and attribution benchmark."""
    from evals.research.runner import load_dataset

    dataset = load_dataset(cases) if cases is not None else load_dataset()
    report = run_benchmark(dataset, cutoff_k=cutoff)
    rendered = json.dumps(report.to_dict(), indent=2)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    typer.echo(rendered)


if __name__ == "__main__":
    app()
