"""Markdown renderers for web slash commands (KB, Exercises, Search, Context, Usage, Traces)."""

from __future__ import annotations

from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.models import ExerciseCardRecord, KnowledgeSearchHit
from rehab_agent.tracing import read_trace_events, summarize_session_usage
from rehab_agent.web.sessions import list_session_summaries


def format_gfm_cell(value: object, *, max_chars: int | None = None) -> str:
    """Format text safely for a GFM table cell (no newlines or unescaped pipes)."""
    cleaned = " ".join(str(value if value is not None else "").split()).replace("|", "/")
    if max_chars is not None and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + "..."
    return cleaned or "-"


def _single_line(value: object) -> str:
    """Collapse internal newlines and repeated whitespace for single-line Markdown bullets."""
    return " ".join(str(value if value is not None else "").split())


def _escape_md_link_text(value: str) -> str:
    """Escape square brackets and collapse newlines inside Markdown link labels."""
    return _single_line(value).replace("[", r"\[").replace("]", r"\]")


def render_context_md(db: RehabDatabase) -> str:
    """Render saved patient conditions, plans, and check-ins as Markdown."""
    snapshot = db.get_patient_snapshot(include_resolved=True)
    if not snapshot:
        return "No conditions saved in local SQLite memory yet."

    sections: list[str] = []
    for item in snapshot:
        c = item["condition"]
        plan = item["latest_plan"]
        checkins = item["recent_checkins"]

        lines = [
            f"### {_single_line(c['diagnosis'])} (ID #{c['id']})",
            f"- **Area / Side:** {_single_line(c['body_area'])} ({_single_line(c['side'])}) · "
            f"**Status:** `{c['status']}`",
        ]
        if c["onset_notes"]:
            lines.append(f"- **History:** {_single_line(c['onset_notes'])}")
        if c["doctor_precautions"]:
            lines.append(f"- **Doctor Precautions:** {_single_line(c['doctor_precautions'])}")
        if c["equipment"]:
            lines.append(f"- **Equipment:** {_single_line(c['equipment'])}")

        if plan:
            sources = ", ".join(f"`{s}`" for s in (plan.get("cited_sources") or [])) or "none"
            lines.append(
                f"- **Latest Plan:** v{plan['version']} — {_single_line(plan['title'])} ({sources})"
            )
        else:
            lines.append("- **Latest Plan:** none saved yet")

        if checkins:
            latest = checkins[0]
            summary = _single_line(latest["notes"] or latest["completed_summary"] or "logged")
            lines.append(
                f"- **Last Check-in ({latest['created_at']}):** "
                f"pain during={latest['pain_during']}, pain 24h={latest['pain_24h']} — {summary}"
            )

        sections.append("\n".join(lines))

    return "\n\n---\n\n".join(sections)


def render_channels_table_md(db: RehabDatabase) -> str:
    """Render configured trusted YouTube channels as a Markdown table."""
    channels = db.list_trusted_channels()
    if not channels:
        return (
            "No trusted YouTube channels configured. "
            "Use `/channels add <name> [@handle]` to add one."
        )

    lines = [
        "| Name | Handle | Focus | Channel ID |",
        "| --- | --- | --- | --- |",
    ]
    for ch in channels:
        handle = f"`{format_gfm_cell(ch['handle'])}`" if ch["handle"] else "-"
        cid = f"`{format_gfm_cell(ch['channel_id'])}`" if ch["channel_id"] else "(auto-resolve)"
        lines.append(
            f"| **{format_gfm_cell(ch['name'])}** | {handle} | "
            f"{format_gfm_cell(ch['focus'])} | {cid} |"
        )
    return "\n".join(lines)


def render_usage_md(settings: Settings, session_id: str) -> str:
    """Render per-turn and cumulative session token usage as a Markdown table."""
    trace_file = settings.traces_dir / f"trace_{session_id}.jsonl"
    summary = summarize_session_usage(trace_file)
    totals = summary["totals"]
    turns = summary["turns"]
    if not turns:
        return f"No token usage recorded for session `{session_id}` yet."

    lines = [
        "| Turn | Time | Cycles | Input | Output | Cache Read | Total |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for t in turns:
        ts = str(t.get("timestamp", ""))[11:19] or "-"
        cyc = str(t["cycles"]) if t["cycles"] is not None else "-"
        lines.append(
            f"| {t['turn']} | {ts} | {cyc} | {t['input_tokens']:,} | "
            f"{t['output_tokens']:,} | {t['cache_read_tokens']:,} | **{t['total_tokens']:,}** |"
        )
    lines.append(
        f"| **Sum** | {totals['turn_count']} turns | - | **{totals['input_tokens']:,}** | "
        f"**{totals['output_tokens']:,}** | {totals['cache_read_tokens']:,} | "
        f"**{totals['total_tokens']:,}** |"
    )

    notes: list[str] = []
    if totals["latest_context_size"] is not None:
        notes.append(f"Latest context size: **{totals['latest_context_size']:,}** tokens")
    if totals.get("subagent_tokens", 0) > 0:
        notes.append(f"includes **{totals['subagent_tokens']:,}** researcher sub-agent tokens")
    if notes:
        lines.extend(["", " · ".join(notes)])
    return "\n".join(lines)


def render_traces_md(settings: Settings, session_id: str) -> str:
    """Render recent session tool traces as a Markdown table."""
    trace_file = settings.traces_dir / f"trace_{session_id}.jsonl"
    events = read_trace_events(trace_file, limit=None)
    tool_events = [e for e in events if e.get("event") in ("tool_start", "tool_end")][-25:]
    if not tool_events:
        return f"No tool traces recorded yet for session `{session_id}`."

    lines = [
        "| Time | Event | Tool | Details |",
        "| --- | --- | --- | --- |",
    ]
    for ev in tool_events:
        ts = str(ev.get("timestamp", ""))[11:19] or "-"
        etype = str(ev.get("event", ""))
        raw_tname = str(ev.get("tool_name", ""))
        tname = f"{ev.get('agent', 'subagent')}:{raw_tname}" if ev.get("is_subagent") else raw_tname
        if etype == "tool_start":
            details = format_gfm_cell(ev.get("tool_input", ""), max_chars=120)
        else:
            dur = ev.get("duration_ms")
            status = ev.get("status", "ok")
            parts = [f"status={status}"]
            if dur is not None:
                parts.append(f"{dur}ms")
            if ev.get("error"):
                parts.append(f"error={ev['error']}")
            details = format_gfm_cell(", ".join(parts), max_chars=120)
        lines.append(f"| {ts} | `{etype}` | `{format_gfm_cell(tname)}` | {details} |")
    return "\n".join(lines)


def render_sessions_md(settings: Settings, active_session_id: str) -> str:
    """Render saved local sessions as a Markdown table."""
    summaries = list_session_summaries(settings.sessions_dir, settings.traces_dir)
    if not summaries:
        return "No saved sessions yet."

    lines = [
        "| Session | Messages | Tokens | Preview |",
        "| --- | --- | --- | --- |",
    ]
    for s in summaries:
        sid = s["session_id"]
        label = f"`{sid}` *(active)*" if sid == active_session_id else f"`{sid}`"
        lines.append(
            f"| {label} | {s['message_count']} | {s['total_tokens']:,} | "
            f"{format_gfm_cell(s['preview'], max_chars=70)} |"
        )
    lines.extend(["", "Use `/resume <name>` to switch or `/new [name]` to start a fresh session."])
    return "\n".join(lines)


def render_kb_list_md(kb: TopicKnowledgeBase) -> str:
    """Render saved Topic Knowledge Bases as a Markdown table."""
    topics = kb.list_topics()
    if not topics:
        return "No Topic Knowledge Bases saved yet."

    lines = [
        "| Slug | Topic | Rev | Evidence Tier | Sources | Verified | Status |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in topics:
        if not item["file_exists"]:
            status = "missing file"
        elif item["is_stale"]:
            age_label = f"{item['age_days']}d" if item["age_days"] is not None else "unknown date"
            status = f"stale ({age_label})"
        elif item["is_low_evidence"]:
            status = "fresh · lower tier"
        else:
            age_label = f"{item['age_days']}d" if item["age_days"] is not None else "0d"
            status = f"fresh ({age_label})"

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
        f"### {_single_line(card['name'])} (`{card['slug']}` · r{card['revision']})",
        f"- **Body Area:** {_single_line(card['body_area'])}"
        + (
            f" · **Pattern:** {_single_line(card['movement_pattern'])}"
            if card["movement_pattern"]
            else ""
        ),
    ]
    if card["aliases"]:
        lines.append(f"- **Aliases:** {', '.join(_single_line(a) for a in card['aliases'])}")
    if card["target_tissues"]:
        lines.append(f"- **Target Tissues:** {_single_line(card['target_tissues'])}")
    if card["equipment"]:
        lines.append(f"- **Equipment:** {_single_line(card['equipment'])}")
    lines.append(f"- **Why it helps:** {_single_line(card['why_it_helps'])}")

    if card["cues"]:
        lines.extend(["", "**Execution Cues**"])
        lines.extend(f"- {_single_line(cue)}" for cue in card["cues"])
    if card["regressions"]:
        lines.extend(["", "**Regressions**"])
        lines.extend(f"- {_single_line(item)}" for item in card["regressions"])
    if card["progressions"]:
        lines.extend(["", "**Progressions**"])
        lines.extend(f"- {_single_line(item)}" for item in card["progressions"])
    if card["precautions"]:
        lines.extend(["", f"> **Precautions:** {_single_line(card['precautions'])}"])

    if card["demo_videos"]:
        lines.extend(["", "**Verified Video Demos**"])
        for vid in card["demo_videos"]:
            trusted = " · Trusted" if vid["is_trusted_channel"] else ""
            chapter = f" — {vid['chapter_title']}" if vid["chapter_title"] else ""
            link_label = _escape_md_link_text(f"{vid['title']}{chapter}")
            lines.append(
                f"- [{link_label}]({vid['url']}) ({_single_line(vid['channel_title'])}{trusted})"
            )

    if card["verified_sources"]:
        lines.extend(["", "**Verified Papers**"])
        for src in card["verified_sources"]:
            year = f" ({src['pub_year']})" if src["pub_year"] else ""
            link_label = _escape_md_link_text(src["title"])
            lines.append(f"- [{link_label}]({src['url']}){year}")

    return "\n".join(lines)


def render_search_results_md(query: str, hits: list[KnowledgeSearchHit]) -> str:
    """Render local SQLite FTS5 search hits as a Markdown table (CLI parity)."""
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
            tier = str(meta.get("evidence_tier") or "")
            prefix = f"[{status} · {tier}] " if tier else f"[{status}] "
            details = f"{prefix}{details}".strip()
        elif hit["entity_type"] == "exercise":
            area = str(meta.get("body_area") or "")
            videos = meta.get("demo_videos")
            vid_count = len(videos) if isinstance(videos, list) else 0
            tag = f"{area} · {vid_count} video(s)" if area else f"{vid_count} video(s)"
            details = f"[{tag}] {details}".strip()
        elif hit["entity_type"] == "video":
            ch = str(meta.get("channel_title") or "")
            trusted = " · Trusted" if meta.get("is_trusted_channel") else ""
            chapters = meta.get("matching_chapters")
            ch_hint = ""
            if isinstance(chapters, list) and chapters:
                first_ch = chapters[0]
                if isinstance(first_ch, dict):
                    ch_hint = f" | ch {first_ch.get('time', '')} {first_ch.get('title', '')}"
            badge = f"{ch}{trusted}{ch_hint}".strip()
            details = f"[{badge}] {details}".strip() if badge else details
        elif hit["entity_type"] == "paper":
            cit = str(meta.get("citation") or hit["entity_id"])
            year = str(meta.get("pub_year") or "")
            tag = f"{cit} {year}".strip()
            details = f"[{tag}] {details}".strip()

        lines.append(
            f"| `{hit['entity_type']}` | `{format_gfm_cell(identifier)}` | "
            f"{format_gfm_cell(hit['title'])} | {format_gfm_cell(details, max_chars=140)} |"
        )
    return "\n".join(lines)
