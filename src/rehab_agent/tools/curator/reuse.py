"""Resolve reusable cards and compare normalized evidence before curation."""

import re
from dataclasses import replace

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import ExerciseCardRecord
from rehab_agent.tools.curator.prompts import ExerciseRequest
from rehab_agent.utils.identifiers import (
    format_canonical_citation,
    parse_youtube_video_ref,
    slugify_slug,
)


def equipment_set(value: str) -> set[str]:
    return {
        " ".join(piece.casefold().split()) for piece in re.split("[,;]", value) if piece.strip()
    }


def resolve_variant(
    db: RehabDatabase, request: ExerciseRequest
) -> tuple[ExerciseRequest, ExerciseCardRecord | None]:
    card = db.get_exercise_card(request.slug or request.name)
    equipment = equipment_set(request.equipment or "")
    if (
        not card
        or not equipment
        or not card["equipment"]
        or equipment == equipment_set(card["equipment"])
    ):
        return request, card

    # A change in required equipment gets its own reusable card.
    variant = slugify_slug(
        card["slug"] + "-" + "-".join(sorted(equipment)), label="equipment variant"
    )
    existing = db.get_exercise_card(variant)
    if existing and (
        existing["slug"] != variant
        or existing["name"].casefold() not in {card["name"].casefold(), request.name.casefold()}
        or equipment_set(existing["equipment"]) != equipment
    ):
        raise ValueError(f"Equipment variant slug {variant} is already in use.")
    return replace(request, slug=variant), existing


def verified_citations(db: RehabDatabase, request: ExerciseRequest) -> list[str]:
    if not request.cited_sources:
        return []
    papers, _ = db.resolve_verified_papers(list(request.cited_sources))
    return [format_canonical_citation(p.get("pmid"), p.get("doi")) for p in papers]


def linked_citations(card: ExerciseCardRecord) -> list[str]:
    return [
        format_canonical_citation(p.get("pmid"), p.get("doi")) for p in card["verified_sources"]
    ]


def needs_refresh(
    request: ExerciseRequest, card: ExerciseCardRecord, citations: list[str], *, search_demos: bool
) -> bool:
    if request.notes or not card["cues"] or (search_demos and not card["demo_videos"]):
        return True
    if request.equipment and not card["equipment"]:
        return True
    if set(citations).difference(linked_citations(card)):
        return True
    attached = {parse_youtube_video_ref(video["url"]) for video in card["demo_videos"]}
    return any(parse_youtube_video_ref(ref) not in attached for ref in request.demo_videos)
