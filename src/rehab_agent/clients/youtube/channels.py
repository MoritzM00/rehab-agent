"""Trusted channel resolution and target selection helpers for YouTubeClient."""

from __future__ import annotations

import html
import re
from typing import NamedTuple

import httpx

from rehab_agent.clients.http import CancelSignal, check_cancel_signal
from rehab_agent.clients.youtube.parsers import dict_field, dict_items, json_dict
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.models import TrustedChannelRecord

YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"

MAX_TRUSTED_CHANNELS_PER_SEARCH = 4
_YT_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


class ChannelTarget(NamedTuple):
    """A resolved channel search target with its verified trust status."""

    label: str
    channel_id: str
    is_trusted: bool


def lookup_channel_id_by_handle(
    client: httpx.Client,
    handle: str,
    *,
    headers: dict[str, str],
) -> str | None:
    """Resolve a YouTube channel ID via exact ``channels.list(forHandle=...)`` lookup."""
    clean_handle = handle.strip().lstrip("@")
    if not clean_handle:
        return None
    resp = client.get(
        YOUTUBE_CHANNELS_URL,
        params={"part": "id,snippet", "forHandle": clean_handle},
        headers=headers,
    )
    resp.raise_for_status()
    items = dict_items(json_dict(resp))
    if not items:
        return None
    return str(items[0].get("id") or "").strip() or None


def lookup_channel_id_by_name(
    client: httpx.Client,
    name: str,
    *,
    headers: dict[str, str],
    exact_title_only: bool = False,
) -> str | None:
    """Resolve a YouTube channel ID by name search, optionally requiring exact title match."""
    clean_name = name.strip()
    if not clean_name:
        return None
    max_results = 5 if exact_title_only else 1
    resp = client.get(
        YOUTUBE_SEARCH_URL,
        params={"part": "snippet", "type": "channel", "q": clean_name, "maxResults": max_results},
        headers=headers,
    )
    resp.raise_for_status()
    items = dict_items(json_dict(resp))
    if not items:
        return None
    if exact_title_only:
        target_cf = clean_name.casefold()
        for item in items:
            snippet = dict_field(item, "snippet")
            title = html.unescape(
                str(snippet.get("title") or snippet.get("channelTitle") or "")
            ).strip()
            if title.casefold() == target_cf:
                cid = str(dict_field(item, "id").get("channelId") or "").strip()
                if cid:
                    return cid
        return None
    return str(dict_field(items[0], "id").get("channelId") or "").strip() or None


def resolve_trusted_channel_id(
    db: RehabDatabase,
    client: httpx.Client,
    channel: TrustedChannelRecord,
    *,
    headers: dict[str, str],
) -> str | None:
    """Resolve a configured trusted channel's UC... ID without fuzzy auto-binding.

    Only exact ``forHandle`` lookups are auto-persisted back into ``trusted_channels``.
    When a channel has no handle configured, an exact normalized title match is used
    for the current search without auto-persisting into SQLite.
    """
    if channel["channel_id"]:
        return channel["channel_id"]

    if channel["handle"]:
        resolved = lookup_channel_id_by_handle(client, channel["handle"], headers=headers)
        if resolved:
            db.upsert_trusted_channel(
                name=channel["name"],
                handle=channel["handle"],
                channel_id=resolved,
                focus=channel["focus"],
            )
        return resolved

    if channel["name"]:
        return lookup_channel_id_by_name(
            client,
            channel["name"],
            headers=headers,
            exact_title_only=True,
        )
    return None


def resolve_target_channels(
    db: RehabDatabase,
    client: httpx.Client,
    preferred_channels: list[str] | None,
    *,
    headers: dict[str, str],
    cancel_signal: CancelSignal | None = None,
) -> list[ChannelTarget]:
    """Resolve target YouTube channels while isolating single-channel transient errors."""
    configured = db.list_trusted_channels()
    configured_ids = {ch["channel_id"] for ch in configured if ch["channel_id"]}
    targets: list[ChannelTarget] = []
    seen_ids: set[str] = set()
    errors: list[httpx.HTTPError] = []

    if preferred_channels is None:
        candidates = configured[:MAX_TRUSTED_CHANNELS_PER_SEARCH]
        for ch in candidates:
            check_cancel_signal(cancel_signal)
            try:
                cid = resolve_trusted_channel_id(db, client, ch, headers=headers)
            except httpx.HTTPError as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (
                    401,
                    403,
                    429,
                ):
                    raise
                errors.append(exc)
                continue
            if cid and cid not in seen_ids:
                seen_ids.add(cid)
                targets.append(ChannelTarget(label=ch["name"], channel_id=cid, is_trusted=True))
        if candidates and not targets and errors:
            raise errors[0]
        return targets

    attempted = 0
    for raw in preferred_channels:
        if len(targets) >= MAX_TRUSTED_CHANNELS_PER_SEARCH:
            break
        query_ch = raw.strip()
        if not query_ch:
            continue
        check_cancel_signal(cancel_signal)
        attempted += 1

        norm_handle = query_ch if query_ch.startswith("@") else f"@{query_ch}"
        matched = next(
            (
                ch
                for ch in configured
                if ch["name"].lower() == query_ch.lower()
                or (ch["handle"] and ch["handle"].lower() == norm_handle.lower())
                or (ch["channel_id"] and ch["channel_id"] == query_ch)
            ),
            None,
        )
        try:
            if matched is not None:
                cid = resolve_trusted_channel_id(db, client, matched, headers=headers)
                label = matched["name"]
                is_trusted = True
            elif _YT_CHANNEL_ID_RE.match(query_ch):
                cid = query_ch
                label = query_ch
                is_trusted = cid in configured_ids
            elif query_ch.startswith("@"):
                cid = lookup_channel_id_by_handle(client, query_ch, headers=headers)
                label = query_ch
                is_trusted = bool(cid and cid in configured_ids)
            else:
                cid = lookup_channel_id_by_name(
                    client, query_ch, headers=headers, exact_title_only=True
                )
                label = query_ch
                is_trusted = bool(cid and cid in configured_ids)
        except httpx.HTTPError as exc:
            errors.append(exc)
            continue

        if cid and cid not in seen_ids:
            seen_ids.add(cid)
            targets.append(ChannelTarget(label=label, channel_id=cid, is_trusted=is_trusted))

    if attempted and not targets and errors:
        raise errors[0]
    return targets


def is_trusted_oembed_author(db: RehabDatabase, channel_id: str, handle: str) -> bool:
    """Return True strictly when an oEmbed ``author_url`` matches a trusted channel ID or handle."""
    cid = channel_id.strip()
    norm_handle = handle.strip().lower()
    if not cid and not norm_handle:
        return False
    for ch in db.list_trusted_channels():
        if cid and ch["channel_id"] and ch["channel_id"] == cid:
            return True
        if norm_handle and ch["handle"] and ch["handle"].strip().lower() == norm_handle:
            return True
    return False
