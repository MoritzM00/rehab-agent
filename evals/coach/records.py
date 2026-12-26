"""Portable fixture records. No cache payloads, patient state or generated Markdown."""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from rehab_agent.storage.kb import (
    DEFAULT_REVIEW_AFTER_DAYS,
    FRONTMATTER_RE,
    HIGH_EVIDENCE_TIERS,
    VERIFIED_SOURCES_HEADING_RE,
    classify_evidence_tier,
)
from rehab_agent.storage.models import PaperRecord, VideoRecord
from rehab_agent.storage.repos.video import DEFAULT_TRUSTED_CHANNELS
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    canonical_youtube_url,
    extract_citations_from_text,
    parse_youtube_video_ref,
)
from rehab_agent.utils.time import format_duration

Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]


class Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_min_length=1, str_strip_whitespace=True
    )


class Manifest(Record):
    schema_version: Literal[1]
    fixture_version: int = Field(gt=0)
    slug: Slug
    title: str
    cited_sources: list[str] = Field(min_length=1)
    review_date: date
    evaluation_date: date
    provenance: str
    reuse_slug: Slug


class Paper(Record):
    pmid: str = Field(pattern=r"^[1-9][0-9]{0,7}$")
    doi: str = Field(pattern=r"^10\.\d{4,9}/\S+$")
    title: str
    authors: str
    journal: str
    pub_year: str = Field(pattern=r"^\d{4}$")
    pub_types: str

    def cached(self) -> PaperRecord:
        return PaperRecord(
            pmid=self.pmid,
            doi=self.doi,
            title=self.title,
            authors=self.authors,
            journal=self.journal,
            pub_year=self.pub_year,
            pub_types=self.pub_types,
            url=canonical_paper_url(self.pmid),
            abstract="",
        )


class Chapter(Record):
    seconds: int = Field(gt=0)
    title: str
    exercise: Slug


class Video(Record):
    video_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{11}$")
    title: str
    channel_id: str = Field(pattern=r"^UC[a-zA-Z0-9_-]{22}$")
    channel_title: str
    published_at: date
    duration_seconds: int = Field(gt=0)
    chapters: list[Chapter] = Field(min_length=1)

    def cached(self) -> VideoRecord:
        return VideoRecord(
            video_id=self.video_id,
            title=self.title,
            channel_id=self.channel_id,
            channel_title=self.channel_title,
            published_at=self.published_at.isoformat(),
            duration_seconds=self.duration_seconds,
            url=canonical_youtube_url(self.video_id),
            is_trusted_channel=False,
            description="",
            transcript="",
            transcript_language="",
            extracted_citations=[],
            chapters=[
                {
                    "seconds": ch.seconds,
                    "time": format_duration(ch.seconds),
                    "title": ch.title,
                    "url": canonical_youtube_url(self.video_id, start_seconds=ch.seconds),
                }
                for ch in self.chapters
            ],
        )


class Exercise(Record):
    slug: Slug
    name: str
    body_area: str
    equipment: str
    why_it_helps: str
    cues: list[str] = Field(min_length=1)
    regressions: list[str] = Field(min_length=1)
    progressions: list[str] = Field(min_length=1)
    cited_sources: list[str]
    demo_videos: list[str]


T = TypeVar("T", bound=Record)


def _records(path: Path, model: type[T], key: str) -> dict[str, T]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path.name}: expected a nonempty array")
    result: dict[str, T] = {}
    for index, row in enumerate(rows):
        label = f"{path.name}[{index}]"
        if not isinstance(row, dict) or not isinstance(row.get(key), str):
            raise ValueError(f"{label}: missing or invalid {key}")
        identifier = row[key]
        if identifier in result:
            raise ValueError(f"{label}: duplicate {identifier}")
        try:
            result[identifier] = model.model_validate_json(json.dumps(row))
        except ValueError as exc:
            raise ValueError(f"{label} {identifier}: {exc}") from exc
    return result


@dataclass
class Fixture:
    manifest: Manifest
    body: str
    papers: dict[str, Paper]
    videos: dict[str, Video]
    exercises: dict[str, Exercise]

    @classmethod
    def load(cls, folder: Path) -> "Fixture":
        try:
            manifest = Manifest.model_validate_json((folder / "manifest.json").read_bytes())
        except ValueError as exc:
            raise ValueError(f"manifest.json: {exc}") from exc
        fixture = cls(
            manifest,
            (folder / "topic.md").read_text(encoding="utf-8").strip(),
            _records(folder / "papers.json", Paper, "pmid"),
            _records(folder / "videos.json", Video, "video_id"),
            _records(folder / "exercises.json", Exercise, "slug"),
        )
        fixture.validate()
        return fixture

    def validate(self) -> None:
        m = self.manifest
        if not 0 <= (m.evaluation_date - m.review_date).days <= DEFAULT_REVIEW_AFTER_DAYS:
            raise ValueError(f"{m.slug}: evaluation outside review window")
        if (
            not self.body
            or FRONTMATTER_RE.match(self.body)
            or VERIFIED_SOURCES_HEADING_RE.search(self.body)
        ):
            raise ValueError(f"{m.slug}: expected topic.md body only")
        papers = {f"PMID:{key}" for key in self.papers}
        sources = papers | {f"YT:{key}" for key in self.videos}
        inline = extract_citations_from_text(self.body, include_youtube=True, include_pmcid=True)
        for ref in m.cited_sources:
            if ref not in sources:
                raise ValueError(f"{m.slug}: missing source {ref}")
        if mismatch := set(inline).symmetric_difference(m.cited_sources):
            raise ValueError(f"{m.slug}: topic.md citation mismatch {sorted(mismatch)}")

        linked = [p.cached() for key, p in self.papers.items() if f"PMID:{key}" in m.cited_sources]
        if classify_evidence_tier(linked) not in HIGH_EVIDENCE_TIERS:
            raise ValueError(f"{m.slug}: no linked guideline or systematic review/meta-analysis")
        if len({paper.doi.casefold() for paper in self.papers.values()}) != len(self.papers):
            raise ValueError(f"{m.slug}: duplicate DOI in papers.json")

        demos: dict[tuple[str, int], str] = {}
        for vid, video in self.videos.items():
            if video.channel_title not in {name for name, _, _ in DEFAULT_TRUSTED_CHANNELS}:
                raise ValueError(f"{vid}: untrusted channel {video.channel_title}")
            for chapter in video.chapters:
                key = (vid, chapter.seconds)
                if (
                    chapter.seconds >= video.duration_seconds
                    or key in demos
                    or chapter.exercise not in self.exercises
                ):
                    raise ValueError(
                        f"{vid}@{chapter.seconds}: invalid chapter for {chapter.exercise}"
                    )
                demos[key] = chapter.exercise
        for slug, card in self.exercises.items():
            for ref in card.cited_sources:
                if ref not in papers:
                    raise ValueError(f"{slug}: missing paper {ref}")
            for demo in card.demo_videos:
                parsed = parse_youtube_video_ref(demo)
                if not parsed or demos.get(parsed) != slug:
                    raise ValueError(f"{slug}: missing or mismatched demo {demo}")
        reuse = self.exercises.get(m.reuse_slug)
        if not reuse or not reuse.demo_videos or not reuse.cited_sources:
            raise ValueError(f"{m.reuse_slug}: expected reusable exercise with demo and paper")
