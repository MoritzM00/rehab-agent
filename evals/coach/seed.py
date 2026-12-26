"""Build an isolated library from reviewed, portable records."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path

from strands.tools.decorator import DecoratedFunctionTool

from evals.coach.records import Fixture, Manifest
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tools.kb import create_kb_tools

SHOULDER = Path(__file__).parent / "fixtures" / "shoulder_impingement"


def midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


@dataclass
class Library:
    db: RehabDatabase
    kb: TopicKnowledgeBase
    manifest: Manifest

    def kb_tools(self, *, on: date | None = None) -> list[DecoratedFunctionTool[..., str]]:
        return create_kb_tools(
            self.kb, read_only=True, now=midnight(on or self.manifest.evaluation_date)
        )


def seed(root: Path, folder: Path = SHOULDER) -> Library:
    """Populate an empty caller-owned temporary directory. Caller controls cleanup."""
    if root.is_symlink() or (root.exists() and (not root.is_dir() or any(root.iterdir()))):
        raise ValueError(f"Expected an empty private directory: {root}")
    fixture = Fixture.load(folder)
    m = fixture.manifest
    db = RehabDatabase(root / "rehab.db")
    kb = TopicKnowledgeBase(db, root / "kb")
    for paper in fixture.papers.values():
        db.cache_paper(paper.cached())
    for video in fixture.videos.values():
        if not db.cache_video(video.cached())["is_trusted_channel"]:
            raise ValueError(f"{video.video_id}: channel not trusted by store")
    for card in fixture.exercises.values():
        db.upsert_exercise_card(
            name=card.name,
            slug=card.slug,
            body_area=card.body_area,
            why_it_helps=card.why_it_helps,
            equipment=card.equipment,
            cues=card.cues,
            progressions=card.progressions,
            regressions=card.regressions,
            cited_sources=card.cited_sources,
            demo_videos=card.demo_videos,
        )
    kb.save_topic(
        topic=m.title,
        slug=m.slug,
        body_md=fixture.body,
        cited_sources=m.cited_sources,
        now=midnight(m.review_date),
    )
    now = midnight(m.evaluation_date)
    topic = kb.read_topic(m.slug, now=now)
    if not topic or topic["freshness_warning"]:
        raise ValueError(f"{m.slug}: missing or stale topic, check review date and evidence tier")
    hits = {(hit["entity_type"], hit["entity_id"]) for hit in kb.search(m.title, now=now, limit=25)}
    for entry in [("topic", m.slug), ("exercise", m.reuse_slug)]:
        if entry not in hits:
            raise ValueError(f"{entry}: missing from search results")
    return Library(db, kb, m)
