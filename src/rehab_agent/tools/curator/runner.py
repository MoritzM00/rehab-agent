"""3-stage deterministic Exercise Card Curator sub-pipeline."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed

import httpx

from rehab_agent.clients.http import OperationCancelledError, check_cancel_signal
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import ExerciseCardRecord
from rehab_agent.tools.curator.prompts import (
    CURATOR_SYSTEM_PROMPT,
    CandidateDemoVideo,
    CuratedCardDraft,
    ExerciseRequest,
    build_curator_prompt,
    parse_curator_output,
)
from rehab_agent.tools.curator.reuse import (
    linked_citations,
    needs_refresh,
    resolve_variant,
    verified_citations,
)
from rehab_agent.tools.curator.videos import (
    collect_cached_video_candidates,
    extract_search_candidates,
)
from rehab_agent.tools.research.pipeline.llm import (
    PipelineTraceEmitter,
    StageLLMCallable,
    create_gemini_stage_llm,
    normalize_stage_response,
)
from rehab_agent.tools.research.pipeline.models import format_task_error
from rehab_agent.tools.responses import redact_secrets, tool_error, tool_json
from rehab_agent.tracing import SimpleTraceHook

_MAX_EXERCISES_PER_CALL = 12
_DEFAULT_PREFERRED_CHANNELS = ("E3 Rehab",)


def _normalize_exercise_requests(
    exercises: Sequence[str | Mapping[str, object]],
    *,
    default_body_area: str,
    default_cited_sources: Sequence[str],
) -> list[ExerciseRequest]:
    """Normalize heterogeneous exercise inputs (strings or dicts) into ExerciseRequest items."""
    requests: list[ExerciseRequest] = []
    seen_names: set[str] = set()
    clean_default_area = default_body_area.strip()
    clean_default_cites = tuple(
        s.strip() for s in default_cited_sources if isinstance(s, str) and s.strip()
    )

    for raw in exercises[:_MAX_EXERCISES_PER_CALL]:
        if isinstance(raw, str):
            name = raw.strip()
            if not name or name.lower() in seen_names:
                continue
            seen_names.add(name.lower())
            requests.append(
                ExerciseRequest(
                    name=name,
                    body_area=clean_default_area or "general",
                    cited_sources=clean_default_cites,
                )
            )
            continue

        if not isinstance(raw, Mapping):
            continue
        name_val = raw.get("name")
        name = name_val.strip() if isinstance(name_val, str) else ""
        if not name or name.lower() in seen_names:
            continue
        seen_names.add(name.lower())

        area_val = raw.get("body_area")
        area = (
            area_val.strip()
            if isinstance(area_val, str) and area_val.strip()
            else (clean_default_area or "general")
        )
        slug_val = raw.get("slug")
        slug = slug_val.strip() if isinstance(slug_val, str) and slug_val.strip() else None
        equip_val = raw.get("equipment")
        equip = equip_val.strip() if isinstance(equip_val, str) and equip_val.strip() else None
        notes_val = raw.get("notes")
        notes = notes_val.strip() if isinstance(notes_val, str) and notes_val.strip() else None

        raw_cites = raw.get("cited_sources")
        cites: list[str] = list(clean_default_cites)
        if isinstance(raw_cites, list):
            for c in raw_cites:
                if isinstance(c, str) and c.strip() and c.strip() not in cites:
                    cites.append(c.strip())

        raw_vids = raw.get("demo_videos")
        vids: list[str] = []
        if isinstance(raw_vids, list):
            for v in raw_vids:
                if isinstance(v, str) and v.strip() and v.strip() not in vids:
                    vids.append(v.strip())

        requests.append(
            ExerciseRequest(
                name=name,
                body_area=area,
                slug=slug,
                equipment=equip,
                notes=notes,
                cited_sources=tuple(cites),
                demo_videos=tuple(vids),
            )
        )
    return requests


def _compact_card_receipt(card: ExerciseCardRecord, *, action: str) -> dict[str, object]:
    """Build a compact receipt for the coach agent so conversation context stays lean."""
    return {
        "slug": card["slug"],
        "name": card["name"],
        "body_area": card["body_area"],
        "action": action,
        "demo_videos": [
            {
                "title": v.get("chapter_title") or v.get("title") or "",
                "channel": v.get("channel_title") or "",
                "url": v["url"],
            }
            for v in card.get("demo_videos", [])
        ],
        "paper_count": len(card.get("verified_sources", [])),
    }


def run_exercise_curator(
    *,
    exercises: Sequence[str | Mapping[str, object]],
    body_area: str = "",
    cited_sources: Sequence[str] | None = None,
    clinical_context: str = "",
    include_videos: bool = True,
    settings: Settings,
    db: RehabDatabase,
    youtube_client: YouTubeClient | None = None,
    stage_llm: StageLLMCallable | None = None,
    parent_trace_hook: SimpleTraceHook | None = None,
    cancel_signal: threading.Event | None = None,
    reuse_only: bool = False,
) -> str:
    """Execute the 3-stage Exercise Card Curator pipeline and return compact JSON tool output."""
    effective_cancel = (
        cancel_signal
        if cancel_signal is not None
        else (parent_trace_hook.active_cancel_signal if parent_trace_hook is not None else None)
    )
    if effective_cancel is not None and effective_cancel.is_set():
        return tool_error("Exercise curation cancelled by user.")

    configured_secrets = (
        settings.gemini_api_key,
        settings.youtube_api_key,
        settings.ncbi_email,
    )

    requests = _normalize_exercise_requests(
        exercises,
        default_body_area=body_area,
        default_cited_sources=cited_sources or (),
    )
    if not requests:
        return tool_error("Provide at least one exercise name to prepare.")

    emitter = PipelineTraceEmitter(parent_trace_hook, agent_name="curator")
    emitter.start_invocation()
    stop_reason: str | None = "end_turn"

    try:
        warnings: list[str] = []
        active_yt = youtube_client or YouTubeClient(
            db,
            api_key=settings.youtube_api_key,
            cancel_signal=effective_cancel,
        )

        # Stage 1: Resolve existing Exercise Cards and local cached video candidates
        check_cancel_signal(effective_cancel, "Exercise curation cancelled by user.")
        existing_by_name: dict[str, ExerciseCardRecord] = {}
        reused_receipts: list[dict[str, object]] = []
        to_curate: list[ExerciseRequest] = []
        candidates_by_name: dict[str, list[CandidateDemoVideo]] = {}

        with emitter.stage(
            "resolve_existing",
            {"count": len(requests), "body_area": body_area or requests[0].body_area},
        ) as st:
            citations_by_name: dict[str, list[str]] = {}
            for request in requests:
                try:
                    req, existing = resolve_variant(db, request)
                except ValueError as exc:
                    warnings.append(str(exc))
                    continue
                citations = verified_citations(db, req)
                if existing is not None:
                    if not needs_refresh(
                        req,
                        existing,
                        citations,
                        search_demos=include_videos and (reuse_only or bool(active_yt.api_key)),
                    ):
                        reused_receipts.append(_compact_card_receipt(existing, action="reused"))
                        continue
                    existing_by_name[req.name.lower()] = existing
                    citations = list(dict.fromkeys([*linked_citations(existing), *citations]))
                citations_by_name[req.name.lower()] = citations
                to_curate.append(req)
                if not reuse_only:
                    candidates_by_name[req.name.lower()] = collect_cached_video_candidates(db, req)

            st.result_preview = json.dumps(
                {"reused": len(reused_receipts), "to_curate": len(to_curate)}
            )

        if reuse_only and (to_curate or warnings):
            return tool_json(
                "unavailable",
                reason="Frozen library cannot create or refresh cards.",
                unavailable=[req.name for req in to_curate],
                cards=reused_receipts,
                reused_count=len(reused_receipts),
                curated_count=0,
                warnings=warnings,
            )

        # Short-circuit if every requested exercise card is already complete in SQLite!
        if not to_curate:
            return tool_json(
                "ok",
                count=len(reused_receipts),
                cards=reused_receipts,
                reused_count=len(reused_receipts),
                curated_count=0,
                **({"warnings": warnings} if warnings else {}),
            )

        # Stage 2: Concurrent YouTube demo search for exercises needing demos
        check_cancel_signal(effective_cancel, "Exercise curation cancelled by user.")
        youtube_skipped = not include_videos or not bool(active_yt.api_key)
        if not include_videos:
            pass
        elif not active_yt.api_key:
            warnings.append("YOUTUBE_API_KEY is not configured; skipped live YouTube demo search.")

        with emitter.stage(
            "search_demos",
            {"exercises": [r.name for r in to_curate], "youtube_skipped": youtube_skipped},
        ) as st:
            searched_count = 0
            if not youtube_skipped:

                def _search_demo_task(req: ExerciseRequest) -> tuple[str, list[CandidateDemoVideo]]:
                    check_cancel_signal(effective_cancel, "Exercise curation cancelled by user.")
                    q = f"{req.name} {req.body_area} rehab exercise".strip()
                    res = active_yt.search_videos(
                        q,
                        preferred_channels=list(_DEFAULT_PREFERRED_CHANNELS),
                        trusted_only=False,
                        max_results=4,
                    )
                    return req.name.lower(), extract_search_candidates(res)

                futures: dict[Future[tuple[str, list[CandidateDemoVideo]]], str] = {}
                executor = ThreadPoolExecutor(max_workers=4)
                cancelled = False
                try:
                    for req in to_curate:
                        futures[executor.submit(_search_demo_task, req)] = req.name
                    for fut in as_completed(futures):
                        label = futures[fut]
                        try:
                            key, found_cands = fut.result()
                        except OperationCancelledError:
                            cancelled = True
                            for pending in futures:
                                pending.cancel()
                            raise
                        except (httpx.HTTPError, ValueError, json.JSONDecodeError, OSError) as exc:
                            warnings.append(
                                f"YouTube demo search failed for '{label}': "
                                f"{format_task_error(exc, secrets=configured_secrets)}"
                            )
                            continue
                        searched_count += 1
                        bucket = candidates_by_name.setdefault(key, [])
                        seen_urls = {c.url for c in bucket}
                        for cand in found_cands:
                            if cand.url not in seen_urls:
                                seen_urls.add(cand.url)
                                bucket.append(cand)
                finally:
                    executor.shutdown(wait=not cancelled, cancel_futures=cancelled)

            st.result_preview = json.dumps(
                {
                    "searched": searched_count,
                    "youtube_skipped": youtube_skipped,
                    "candidate_urls": sum(len(v) for v in candidates_by_name.values()),
                }
            )

        # Stage 3: Single-pass fast-model curation + deterministic SQLite persistence
        check_cancel_signal(effective_cancel, "Exercise curation cancelled by user.")
        active_llm = stage_llm or create_gemini_stage_llm(
            settings=settings,
            cancel_signal=effective_cancel,
            agent_prefix="curator",
            agent_display_name="Exercise Curator",
        )

        saved_receipts: list[dict[str, object]] = list(reused_receipts)
        curated_count = 0

        with emitter.stage(
            "curate_cards",
            {
                "exercises": [r.name for r in to_curate],
                "allowed_citations": len({c for refs in citations_by_name.values() for c in refs}),
            },
        ) as st:
            prompt = build_curator_prompt(
                requests=to_curate,
                existing_cards=existing_by_name,
                candidates_by_name=candidates_by_name,
                citations_by_name=citations_by_name,
                clinical_context=clinical_context,
            )
            drafts: list[CuratedCardDraft] = []
            try:
                resp = normalize_stage_response(
                    active_llm(
                        stage="curate_cards",
                        system_prompt=CURATOR_SYSTEM_PROMPT,
                        user_prompt=prompt,
                        temperature=0.1,
                    )
                )
                emitter.record_usage(resp.usage)
                drafts = parse_curator_output(resp.text)
            except OperationCancelledError:
                raise
            except Exception as exc:
                safe_err = redact_secrets(str(exc), secrets=configured_secrets)
                warnings.append(
                    f"Exercise curator LLM failed ({type(exc).__name__}: {safe_err}); "
                    "no new cards were saved for this batch."
                )

            req_by_name = {r.name.lower(): r for r in to_curate}
            for draft in drafts:
                key = draft.name.lower()
                req = req_by_name.pop(key, None)
                if req is None:
                    warnings.append(f"Ignored unexpected or duplicate exercise: {draft.name}")
                    continue
                existing = existing_by_name.get(key)
                action = "updated" if existing is not None else "created"
                allowed_urls = {candidate.url for candidate in candidates_by_name[key][:8]}
                if existing:
                    allowed_urls.update(video["url"] for video in existing["demo_videos"])
                filtered_videos = [url for url in draft.demo_videos if url in allowed_urls][:2]
                filtered_cites = [c for c in draft.cited_sources if c in citations_by_name[key]]
                if existing:
                    filtered_videos = list(
                        dict.fromkeys(
                            [*(v["url"] for v in existing["demo_videos"]), *filtered_videos]
                        )
                    )
                    filtered_cites = list(
                        dict.fromkeys([*linked_citations(existing), *filtered_cites])
                    )
                # Storage derives new slugs from the requested name unless explicitly supplied.
                slug = existing["slug"] if existing else req.slug
                try:
                    saved = db.upsert_exercise_card(
                        name=existing["name"] if existing else req.canonical_name or draft.name,
                        body_area=draft.body_area,
                        why_it_helps=draft.why_it_helps,
                        cues=list(draft.cues),
                        slug=slug,
                        aliases=list(draft.aliases) or None,
                        target_tissues=draft.target_tissues,
                        movement_pattern=draft.movement_pattern,
                        equipment=(existing["equipment"] if existing else "")
                        or req.equipment
                        or draft.equipment,
                        regressions=list(draft.regressions) or None,
                        progressions=list(draft.progressions) or None,
                        precautions=draft.precautions,
                        demo_videos=filtered_videos or None,
                        cited_sources=filtered_cites or None,
                    )
                except ValueError as exc:
                    warnings.append(f"Could not save exercise '{draft.name}': {exc}")
                    continue
                saved_receipts.append(_compact_card_receipt(saved, action=action))
                curated_count += 1

            for missing in req_by_name.values():
                warnings.append(f"Curator omitted exercise: {missing.name}")
            st.result_preview = json.dumps({"saved": curated_count, "reused": len(reused_receipts)})

        payload: dict[str, object] = {
            "count": len(saved_receipts),
            "reused_count": len(reused_receipts),
            "curated_count": curated_count,
            "cards": saved_receipts,
        }
        if warnings:
            payload["warnings"] = warnings
        return tool_json("ok", **payload)
    except OperationCancelledError:
        stop_reason = "cancelled"
        return tool_error("Exercise curation cancelled by user.")
    except Exception as exc:
        stop_reason = "error"
        safe_msg = redact_secrets(str(exc), secrets=configured_secrets)
        return tool_error(f"Exercise curator failed: {safe_msg}")
    finally:
        emitter.end_invocation(stop_reason=stop_reason)
