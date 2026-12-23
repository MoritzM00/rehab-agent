"""Keep concurrent discovery and card writes bound to a single exercise request."""

from collections import defaultdict
from dataclasses import replace

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import ExerciseCardRecord
from rehab_agent.tools.curator.prompts import CandidateDemoVideo, CuratedCardDraft, ExerciseRequest
from rehab_agent.tools.curator.reuse import equipment_set
from rehab_agent.utils.identifiers import (
    extract_citations_from_text,
    parse_youtube_video_ref,
    slugify_slug,
)


def reserve_variant(
    db: RehabDatabase,
    reserved: dict[str, ExerciseRequest],
    req: ExerciseRequest,
    existing: ExerciseCardRecord | None,
) -> tuple[ExerciseRequest, ExerciseCardRecord | None]:
    """Apply the usual equipment suffix even when the base is new in this batch."""
    slug = existing["slug"] if existing else slugify_slug(req.slug or req.name)
    prior = reserved.get(slug)
    if prior:
        equipment = equipment_set(req.equipment or "")
        if (
            req.name.casefold() != prior.name.casefold()
            or not equipment
            or not prior.equipment
            or equipment == equipment_set(prior.equipment)
        ):
            raise ValueError(f"{req.request_id} duplicates exercise slug {slug}.")
        slug = slugify_slug(slug + "-" + "-".join(sorted(equipment)))
        if slug in reserved or db.exercises.get_card(slug):
            raise ValueError(f"Equipment variant slug {slug} is already in use.")
        req = replace(req, slug=slug)
        existing = None
    reserved[slug] = req
    return req, existing


def scope_candidates(
    requests: list[ExerciseRequest],
    existing: dict[str, ExerciseCardRecord],
    candidates: dict[str, list[CandidateDemoVideo]],
) -> None:
    """Withhold ambiguous search hits unless explicitly supplied or already linked."""
    owners: dict[tuple[str, int], set[str]] = defaultdict(set)
    explicit: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for req in requests:
        key = req.request_id
        for candidate in candidates.get(key, []):
            if ref := parse_youtube_video_ref(candidate.url):
                owners[ref].add(key)
        supplied = list(req.demo_videos)
        if key in existing:
            supplied.extend(v["url"] for v in existing[key]["demo_videos"])
        for url in supplied:
            if ref := parse_youtube_video_ref(url):
                explicit[key].add(ref)
                owners[ref].add(key)
    for key, items in candidates.items():
        candidates[key] = [
            item
            for item in items
            if (ref := parse_youtube_video_ref(item.url))
            and (len(owners[ref]) == 1 or ref in explicit[key])
        ][:8]


def save_draft(
    db: RehabDatabase,
    req: ExerciseRequest,
    draft: CuratedCardDraft,
    existing: ExerciseCardRecord | None,
    candidates: list[CandidateDemoVideo],
    citations: list[str],
) -> ExerciseCardRecord:
    """Validate item identity and evidence before attempting a revision-guarded write."""
    if draft.name.casefold() != req.name.casefold():
        raise ValueError("Name does not match request_id.")
    requested = (existing["equipment"] if existing else "") or req.equipment
    if requested and draft.equipment and equipment_set(requested) != equipment_set(draft.equipment):
        raise ValueError("Equipment does not match request_id.")
    prose = "\n".join(
        filter(
            None,
            (
                draft.name,
                draft.body_area,
                *draft.aliases,
                draft.target_tissues,
                draft.movement_pattern,
                draft.equipment,
                draft.why_it_helps,
                *draft.cues,
                *draft.regressions,
                *draft.progressions,
                draft.precautions,
            ),
        )
    )
    inline = extract_citations_from_text(prose, include_youtube=True, include_pmcid=True)
    if set(inline).difference(citations):
        raise ValueError("Unapproved inline citation or demo.")
    allowed_urls = {candidate.url for candidate in candidates}
    if existing:
        allowed_urls.update(v["url"] for v in existing["demo_videos"])
    videos = [url for url in draft.demo_videos if url in allowed_urls]
    papers = [cite for cite in draft.cited_sources if cite in citations]
    if existing and (
        len(videos) != len(draft.demo_videos) or len(papers) != len(draft.cited_sources)
    ):
        raise ValueError("Unapproved evidence on refresh. Previous card retained.")
    return db.exercises.upsert_card(
        expected_revision=existing["revision"] if existing else 0,
        name=existing["name"] if existing else req.canonical_name or req.name,
        body_area=draft.body_area,
        why_it_helps=draft.why_it_helps,
        cues=list(draft.cues),
        slug=existing["slug"] if existing else req.slug,
        aliases=list(draft.aliases) or None,
        target_tissues=draft.target_tissues,
        movement_pattern=draft.movement_pattern,
        equipment=requested or draft.equipment,
        regressions=list(draft.regressions) or None,
        progressions=list(draft.progressions) or None,
        precautions=draft.precautions,
        demo_videos=videos[:2] or None,
        cited_sources=papers or None,
    )
