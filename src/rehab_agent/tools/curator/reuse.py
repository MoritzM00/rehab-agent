"""Resolve reusable cards and compare normalized evidence before curation."""

from dataclasses import replace

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import ExerciseCardRecord
from rehab_agent.tools.curator.prompts import ExerciseRequest
from rehab_agent.utils.equipment import equipment_set as equipment_set
from rehab_agent.utils.identifiers import (
    format_canonical_citation,
    parse_youtube_video_ref,
    slugify_slug,
)


def _matches_base(base: ExerciseCardRecord, name: str) -> bool:
    return name.casefold() in {label.casefold() for label in (base["name"], *base["aliases"])}


def _base_card(db: RehabDatabase, card: ExerciseCardRecord) -> ExerciseCardRecord:
    """Follow generated equipment suffixes only when the parent confirms the identity."""
    while card["equipment"]:
        suffix = "-" + slugify_slug("-".join(sorted(equipment_set(card["equipment"]))))
        parent_slug = card["slug"].removesuffix(suffix)
        if parent_slug == card["slug"]:
            break
        parent = db.exercises.get_card(parent_slug)
        if not parent or parent["slug"] != parent_slug or not _matches_base(parent, card["name"]):
            break
        card = parent
    return card


def resolve_variant(
    db: RehabDatabase, request: ExerciseRequest
) -> tuple[ExerciseRequest, ExerciseCardRecord | None]:
    card = db.exercises.get_card(request.slug or request.name)
    if card and request.slug and not _matches_base(card, request.name):
        base = _base_card(db, card)
        if not _matches_base(base, request.name) and slugify_slug(request.name) not in {
            card["slug"],
            base["slug"],
        }:
            raise ValueError(
                f"{request.request_id}: slug {request.slug} identifies a different exercise."
            )
    equipment = equipment_set(request.equipment or "")
    if (
        not card
        or not equipment
        or not card["equipment"]
        or equipment == equipment_set(card["equipment"])
    ):
        return request, card

    card = _base_card(db, card)
    if equipment == equipment_set(card["equipment"]):
        return replace(request, slug=card["slug"]), card

    variant = slugify_slug(
        card["slug"] + "-" + "-".join(sorted(equipment)), label="equipment variant"
    )
    existing = db.exercises.get_card(variant)
    if existing and (
        existing["slug"] != variant
        or not _matches_base(card, existing["name"])
        or equipment_set(existing["equipment"]) != equipment
    ):
        raise ValueError(f"Equipment variant slug {variant} is already in use.")
    return replace(request, slug=variant, canonical_name=card["name"]), existing


def verified_citations(db: RehabDatabase, request: ExerciseRequest) -> list[str]:
    if not request.cited_sources:
        return []
    papers, _ = db.papers.resolve_verified_papers(list(request.cited_sources))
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
