"""Markdown renderers for KB, Exercise Card, and FTS5 search web slash commands."""

from __future__ import annotations

from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import ExerciseCardRecord, KnowledgeSearchHit


def format_gfm_cell(value: object, *, max_chars: int | None = None) -> str:
    """Format text safely for a GFM table cell (no newlines or unescaped pipes)."""
    cleaned = " ".join(str(value if value is not None else "").split()).replace("|", "/")
    if max_chars is not None and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + "..."
    return cleaned or "-"


def render_kb_list_md(kb: TopicKnowledgeBase) -> str:
    """Render saved Topic Knowledge Bases as a Markdown table."""
    topics = kb.list_topics()
    if not topics:
        return f"No Topic Knowledge Bases saved yet in `{kb.kb_dir}`."

    lines = [
        "| Slug | Topic | Rev | Evidence Tier | Sources | Verified | Status |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in topics:
        if not item["file_exists"]:
            status = "missing file"
        elif item["is_stale"]:
            status = f"stale ({item['age_days']}d)"
        elif item["is_low_evidence"]:
            status = "fresh · lower tier"
        else:
            status = f"fresh ({item['age_days']}d)"

        lines.append(
            f"| `{format_gfm_cell(item['slug'])}` | {format_gfm_cell(item['topic'])} | "
            f"r{item['revision']} | `{format_gfm_cell(item['evidence_tier'])}` | "
            f"{item['source_count']} | {format_gfm_cell(item['last_verified_at'])} | {status} |"
        )
    lines.extend(["", "Run `/kb <slug>` to read a topic brief."])
    return "\n".join(lines)


def render_exercises_list_md(db: RehabDatabase) -> str:
    """Render saved Exercise Cards as a Markdown table."""
    cards = db.list_exercise_cards()
    if not cards:
        return "No Exercise Cards saved yet."

    lines = [
        "| Slug | Exercise | Area | Equipment | Videos | Papers | Rev |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in cards:
        lines.append(
            f"| `{format_gfm_cell(item['slug'])}` | {format_gfm_cell(item['name'])} | "
            f"{format_gfm_cell(item['body_area'])} | {format_gfm_cell(item['equipment'])} | "
            f"{item['demo_video_count']} | {item['paper_count']} | r{item['revision']} |"
        )
    lines.extend(["", "Run `/exercises <slug>` to inspect a single exercise card."])
    return "\n".join(lines)


def render_exercise_card_md(card: ExerciseCardRecord) -> str:
    """Render a full structured Exercise Card as Markdown."""
    lines = [
        f"### {card['name']} (`{card['slug']}` · r{card['revision']})",
        f"- **Body Area:** {card['body_area']}"
        + (f" · **Pattern:** {card['movement_pattern']}" if card["movement_pattern"] else ""),
    ]
    if card["aliases"]:
        lines.append(f"- **Aliases:** {', '.join(card['aliases'])}")
    if card["target_tissues"]:
        lines.append(f"- **Target Tissues:** {card['target_tissues']}")
    if card["equipment"]:
        lines.append(f"- **Equipment:** {card['equipment']}")
    lines.append(f"- **Why it helps:** {card['why_it_helps']}")

    if card["cues"]:
        lines.extend(["", "**Execution Cues**"])
        lines.extend(f"- {cue}" for cue in card["cues"])
    if card["regressions"]:
        lines.extend(["", "**Regressions**"])
        lines.extend(f"- {item}" for item in card["regressions"])
    if card["progressions"]:
        lines.extend(["", "**Progressions**"])
        lines.extend(f"- {item}" for item in card["progressions"])
    if card["precautions"]:
        lines.extend(["", f"> **Precautions:** {card['precautions']}"])

    if card["demo_videos"]:
        lines.extend(["", "**Verified Video Demos**"])
        for vid in card["demo_videos"]:
            trusted = " · Trusted" if vid["is_trusted_channel"] else ""
            chapter = f" — {vid['chapter_title']}" if vid["chapter_title"] else ""
            lines.append(
                f"- [{vid['title']}{chapter}]({vid['url']}) ({vid['channel_title']}{trusted})"
            )

    if card["verified_sources"]:
        lines.extend(["", "**Verified Papers**"])
        for src in card["verified_sources"]:
            year = f" ({src['pub_year']})" if src["pub_year"] else ""
            lines.append(f"- [{src['title']}]({src['url']}){year}")

    return "\n".join(lines)


def render_search_results_md(query: str, hits: list[KnowledgeSearchHit]) -> str:
    """Render local SQLite FTS5 search hits as a Markdown table."""
    if not hits:
        return f"No local knowledge matches for `{query}`."

    lines = [
        "| Type | ID / Slug | Title | Details |",
        "| --- | --- | --- | --- |",
    ]
    for hit in hits:
        meta = hit["metadata"]
        identifier = str(meta.get("citation") or meta.get("slug") or hit["entity_id"])
        details = hit["snippet"]
        if hit["entity_type"] == "topic":
            status = "stale" if meta.get("is_stale") else "fresh"
            details = f"[{status}] {details}".strip()
        elif hit["entity_type"] == "exercise":
            area = str(meta.get("body_area") or "")
            details = f"[{area}] {details}".strip() if area else details
        elif hit["entity_type"] == "video":
            ch = str(meta.get("channel_title") or "")
            details = f"[{ch}] {details}".strip() if ch else details
        lines.append(
            f"| `{hit['entity_type']}` | `{format_gfm_cell(identifier)}` | "
            f"{format_gfm_cell(hit['title'])} | {format_gfm_cell(details, max_chars=120)} |"
        )
    return "\n".join(lines)
