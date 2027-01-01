"""One private artifact directory per explicitly requested synthetic trial."""

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

TOPICS = (
    "Shoulder impingement",
    "Achilles tendinopathy",
    "Patellar tendinopathy",
    "Peroneal tendinopathy",
)
QUESTIONS = """For adults, summarize current terminology, guideline recommendations, exercise
selection, load and frequency, progression, pain monitoring, adjuncts, precautions and gaps.
Compare relevant trials and reviews with effect sizes and certainty where available.
Include practical exercise examples with equipment, steps, cues, starting dose, regressions,
progressions, task return criteria and credible video demonstrations where available.
Separate study protocols, recommendations and practical extrapolations. Cite sources inline
with verifiable identifiers. Identify unavailable full text and indirect evidence.
General education only. Do not diagnose or prescribe for an individual."""


class Trial:
    def __init__(self, root: Path, topic: str, provider: str, model: str):
        if topic not in TOPICS:
            raise ValueError("Choose a synthetic topic")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = Path(tempfile.mkdtemp(prefix=f"{provider}-", dir=root))
        self.info: dict[str, object] = dict(
            provider=provider,
            model=model,
            topic=topic,
            questions=QUESTIONS,
            started=datetime.now(UTC).isoformat(),
            status="started",
            cost_usd=None,
            subscription_credits=None,
        )
        self.save()

    def write(self, name: str, body: str) -> None:
        path = self.path / name
        path.touch(mode=0o600, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def save(self) -> None:
        self.write("trial.json", json.dumps(self.info, indent=2) + "\n")
