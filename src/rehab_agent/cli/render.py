"""Rich terminal views for banners, context snapshots, KB tables, traces, and usage."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from rehab_agent.cli.sessions import list_saved_sessions
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.storage.kb.format import FRONTMATTER_RE
from rehab_agent.storage.models import ExerciseCardRecord, KBTopicDetail, KnowledgeSearchHit
from rehab_agent.storage.reset import ResetCounts, ResetScope
from rehab_agent.tracing import read_trace_events, summarize_session_usage

SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("/context", "", "Show saved diagnoses, latest plans, and recent check-ins in SQLite"),
    ("/kb", "[slug]", "List saved Topic Knowledge Bases, or view one by slug"),
    ("/exercises", "[slug]", "List saved Exercise Cards, or view one by slug"),
    ("/search", "<query>", "Search local KBs, Exercise Cards, cached videos, and papers"),
    ("/channels", "[add|remove]", "List or manage trusted YouTube channels"),
    ("/usage", "", "Show per-turn and cumulative token usage for the current session"),
    ("/traces", "", "Show recent tool-call traces for the current session"),
    ("/sessions", "", "List saved local conversation sessions"),
    ("/resume", "<name>", "Resume an existing saved conversation session"),
    ("/new", "[name]", "Start a fresh session (optionally with a custom name)"),
    ("/help", "", "Show this help table"),
    ("/quit", "", "Exit rehab-agent"),
)


def _esc(value: object) -> str:
    return escape(str(value))


def _styled_table(title: str) -> Table:
    return Table(title=title, show_header=True, header_style="bold cyan")


def print_banner(console: Console, settings: Settings, session_id: str) -> None:
    console.print(
        Panel.fit(
            f"[bold cyan]Rehab Agent[/bold cyan] [dim](Strands Agents + {_esc(settings.gemini_model_id)})[/dim]\n"
            f"[dim]Session:[/dim] [bold]{_esc(session_id)}[/bold]   "
            f"[dim]Local DB:[/dim] {_esc(settings.db_path)}\n"
            f"[yellow]Note:[/yellow] Bring a doctor's diagnosis (not a diagnostic tool). "
            f"Keep inputs anonymized on the Gemini Free Tier.\n"
            f"[dim]Type /help for commands, Tab to autocomplete, Alt+Enter or Ctrl+J for newline, /quit to exit.[/dim]",
            border_style="cyan",
        )
    )


def print_help(console: Console) -> None:
    table = _styled_table("CLI Commands")
    table.add_column("Command", style="bold")
    table.add_column("Description")
    for cmd, arg_hint, description in SLASH_COMMANDS:
        label = f"{cmd} {arg_hint}".strip()
        table.add_row(_esc(label), _esc(description))
    console.print(table)


def print_sessions(console: Console, sessions_dir: Path) -> None:
    saved = list_saved_sessions(sessions_dir)
    if saved:
        console.print("[bold]Saved sessions:[/bold] " + ", ".join(_esc(s) for s in saved))
    else:
        console.print("[dim]No saved sessions yet.[/dim]")


def print_context(console: Console, db: RehabDatabase) -> None:
    snapshot = db.get_patient_snapshot(include_resolved=True)
    if not snapshot:
        console.print("[dim]No conditions saved in local SQLite memory yet.[/dim]")
        return

    for item in snapshot:
        c = item["condition"]
        plan = item["latest_plan"]
        checkins = item["recent_checkins"]

        lines = [
            f"[bold]Diagnosis:[/bold] {_esc(c['diagnosis'])} (ID #{c['id']})",
            f"[bold]Area / Side:[/bold] {_esc(c['body_area'])} ({_esc(c['side'])})  |  [bold]Status:[/bold] {_esc(c['status'])}",
        ]
        if c["onset_notes"]:
            lines.append(f"[bold]History:[/bold] {_esc(c['onset_notes'])}")
        if c["doctor_precautions"]:
            lines.append(f"[bold]Doctor Precautions:[/bold] {_esc(c['doctor_precautions'])}")
        if c["equipment"]:
            lines.append(f"[bold]Equipment:[/bold] {_esc(c['equipment'])}")

        if plan:
            sources = ", ".join(plan.get("cited_sources") or []) or "none recorded"
            lines.append(
                f"[bold]Latest Plan:[/bold] v{plan['version']} — {_esc(plan['title'])} "
                f"[dim](sources: {_esc(sources)})[/dim]"
            )
        else:
            lines.append("[bold]Latest Plan:[/bold] [dim]none saved yet[/dim]")

        if checkins:
            latest = checkins[0]
            note_text = latest["notes"] or latest["completed_summary"] or "logged"
            pain_during = "-" if latest["pain_during"] is None else str(latest["pain_during"])
            pain_24h = "-" if latest["pain_24h"] is None else str(latest["pain_24h"])
            lines.append(
                f"[bold]Last Check-in ({_esc(latest['created_at'])}):[/bold] "
                f"pain during={_esc(pain_during)}, pain 24h={_esc(pain_24h)} — "
                f"{_esc(note_text)}"
            )

        console.print(Panel("\n".join(lines), border_style="green"))


def print_kb(console: Console, kb: TopicKnowledgeBase) -> None:
    topics = kb.list_topics()
    if not topics:
        console.print(f"[dim]No Topic Knowledge Bases saved yet in {_esc(kb.kb_dir)}.[/dim]")
        return

    table = _styled_table(f"Topic Knowledge Bases ({_esc(kb.kb_dir)})")
    table.add_column("Slug", style="bold", no_wrap=True)
    table.add_column("Topic")
    table.add_column("Rev", justify="right", style="dim")
    table.add_column("Evidence Tier")
    table.add_column("Sources", justify="right")
    table.add_column("Verified")
    table.add_column("Status")

    for item in topics:
        age = item["age_days"]
        age_label = f"{age}d" if age is not None else "unknown date"
        if not item["file_exists"]:
            status = "[bold red]missing file[/bold red]"
        elif item["is_stale"]:
            status = f"[bold yellow]stale ({age_label})[/bold yellow]"
        elif item["is_low_evidence"]:
            status = "[yellow]fresh · lower tier[/yellow]"
        else:
            status = f"[green]fresh ({age_label})[/green]"

        table.add_row(
            _esc(item["slug"]),
            _esc(item["topic"]),
            f"r{item['revision']}",
            _esc(item["evidence_tier"]),
            str(item["source_count"]),
            _esc(item["last_verified_at"]),
            status,
        )

    console.print(table)


def print_kb_entry(console: Console, entry: KBTopicDetail) -> None:
    if entry.get("freshness_warning"):
        console.print(Panel(_esc(entry["freshness_warning"]), border_style="yellow"))
    body_md = FRONTMATTER_RE.sub("", str(entry["content_md"])).lstrip()
    console.print(Markdown(body_md))


def print_exercises(
    console: Console,
    db: RehabDatabase,
    *,
    body_area: str | None = None,
) -> None:
    cards = db.list_exercise_cards(body_area=body_area)
    if not cards:
        suffix = f" for '{_esc(body_area)}'" if body_area else ""
        console.print(f"[dim]No Exercise Cards saved yet{suffix}.[/dim]")
        return

    title = f"Exercise Cards ({_esc(body_area)})" if body_area else "Exercise Cards"
    table = _styled_table(title)
    table.add_column("Slug", style="bold", no_wrap=True)
    table.add_column("Exercise")
    table.add_column("Area")
    table.add_column("Equipment")
    table.add_column("Videos", justify="right")
    table.add_column("Papers", justify="right")
    table.add_column("Rev", justify="right", style="dim")

    for item in cards:
        table.add_row(
            _esc(item["slug"]),
            _esc(item["name"]),
            _esc(item["body_area"]),
            _esc(item["equipment"] or "-"),
            str(item["demo_video_count"]),
            str(item["paper_count"]),
            f"r{item['revision']}",
        )

    console.print(table)


def print_exercise_card(console: Console, card: ExerciseCardRecord) -> None:
    lines = [
        f"[bold cyan]{_esc(card['name'])}[/bold cyan] [dim]({_esc(card['slug'])} · r{card['revision']})[/dim]",
        f"[bold]Body Area:[/bold] {_esc(card['body_area'])}"
        + (
            f"  |  [bold]Pattern:[/bold] {_esc(card['movement_pattern'])}"
            if card["movement_pattern"]
            else ""
        ),
    ]
    if card["aliases"]:
        lines.append(f"[bold]Aliases:[/bold] {_esc(', '.join(card['aliases']))}")
    if card["target_tissues"]:
        lines.append(f"[bold]Target Tissues:[/bold] {_esc(card['target_tissues'])}")
    if card["equipment"]:
        lines.append(f"[bold]Equipment:[/bold] {_esc(card['equipment'])}")
    lines.append("")
    lines.append(f"[bold]Why it helps:[/bold] {_esc(card['why_it_helps'])}")

    if card["cues"]:
        lines.append("\n[bold]Execution Cues:[/bold]")
        lines.extend(f"  • {_esc(cue)}" for cue in card["cues"])
    if card["regressions"]:
        lines.append("\n[bold]Regressions:[/bold]")
        lines.extend(f"  • {_esc(item)}" for item in card["regressions"])
    if card["progressions"]:
        lines.append("\n[bold]Progressions:[/bold]")
        lines.extend(f"  • {_esc(item)}" for item in card["progressions"])
    if card["precautions"]:
        lines.append(f"\n[bold yellow]Precautions:[/bold yellow] {_esc(card['precautions'])}")

    if card["demo_videos"]:
        lines.append("\n[bold]Verified Video Demos:[/bold]")
        for vid in card["demo_videos"]:
            trusted = " · Trusted" if vid["is_trusted_channel"] else ""
            chapter = f" — {_esc(vid['chapter_title'])}" if vid["chapter_title"] else ""
            lines.append(
                f"  • {_esc(vid['title'])}{chapter} ({_esc(vid['channel_title'])}{trusted})\n"
                f"    {_esc(vid['url'])}"
            )

    if card["verified_sources"]:
        lines.append("\n[bold]Verified Papers:[/bold]")
        for src in card["verified_sources"]:
            year = f" ({_esc(src['pub_year'])})" if src["pub_year"] else ""
            lines.append(f"  • {_esc(src['title'])}{year} — {_esc(src['url'])}")

    console.print(Panel("\n".join(lines), border_style="cyan"))


def print_search_results(
    console: Console,
    query: str,
    hits: list[KnowledgeSearchHit],
    *,
    scope: str = "all",
) -> None:
    if not hits:
        console.print(
            f"[dim]No local knowledge matches for '{_esc(query)}' (scope={_esc(scope)}).[/dim]"
        )
        return

    table = _styled_table(f"Local Knowledge Search: '{_esc(query)}' (scope={_esc(scope)})")
    table.add_column("Type", style="bold cyan", no_wrap=True)
    table.add_column("ID / Slug", style="bold")
    table.add_column("Title")
    table.add_column("Details")

    for hit in hits:
        meta = hit["metadata"]
        details = hit["snippet"]
        if hit["entity_type"] == "topic":
            status = "stale" if meta.get("is_stale") else "fresh"
            tier = str(meta.get("evidence_tier") or "")
            prefix = f"[{status} · {tier}] " if tier else f"[{status}] "
            details = prefix + details
        elif hit["entity_type"] == "exercise":
            area = str(meta.get("body_area") or "")
            videos = meta.get("demo_videos")
            vid_count = len(videos) if isinstance(videos, list) else 0
            details = f"[{area} · {vid_count} video(s)] {details}".strip()
        elif hit["entity_type"] == "video":
            ch = str(meta.get("channel_title") or "")
            trusted = " · Trusted" if meta.get("is_trusted_channel") else ""
            chapters = meta.get("matching_chapters")
            ch_hint = ""
            if isinstance(chapters, list) and chapters:
                first_ch = chapters[0]
                if isinstance(first_ch, dict):
                    ch_hint = f" | ch {first_ch.get('time', '')} {first_ch.get('title', '')}"
            details = f"[{ch}{trusted}{ch_hint}] {details}".strip()
        elif hit["entity_type"] == "paper":
            cit = str(meta.get("citation") or hit["entity_id"])
            year = str(meta.get("pub_year") or "")
            details = f"[{cit} {year}] {details}".strip()

        table.add_row(
            _esc(hit["entity_type"]),
            _esc(meta.get("citation") or meta.get("slug") or hit["entity_id"]),
            _esc(hit["title"]),
            _esc(details[:140]),
        )

    console.print(table)


def print_channels(console: Console, db: RehabDatabase) -> None:
    channels = db.list_trusted_channels()
    if not channels:
        console.print(
            "[dim]No trusted YouTube channels configured. "
            "Use `rehab-agent channels add <name> --handle @Handle` or `/channels add <name> @Handle`.[/dim]"
        )
        return

    table = _styled_table("Trusted YouTube Channels")
    table.add_column("Name", style="bold", no_wrap=True)
    table.add_column("Handle", style="cyan")
    table.add_column("Focus")
    table.add_column("Channel ID", style="dim")

    for ch in channels:
        table.add_row(
            _esc(ch["name"]),
            _esc(ch["handle"] or "-"),
            _esc(ch["focus"] or "-"),
            _esc(ch["channel_id"] or "(auto-resolve)"),
        )

    console.print(table)


def print_traces(console: Console, trace_file: Path) -> None:
    events = read_trace_events(trace_file, limit=None)
    tool_events = [e for e in events if e.get("event") in ("tool_start", "tool_end")][-25:]
    if not tool_events:
        console.print(f"[dim]No tool traces recorded yet ({_esc(trace_file)}).[/dim]")
        return

    table = _styled_table(f"Recent Tool Traces ({_esc(trace_file.name)})")
    table.add_column("Time", style="dim")
    table.add_column("Event")
    table.add_column("Tool", style="bold")
    table.add_column("Details")

    for ev in tool_events:
        ts = str(ev.get("timestamp", ""))[11:19]
        etype = str(ev.get("event", ""))
        raw_tname = str(ev.get("tool_name", ""))
        tname = f"{ev.get('agent', 'subagent')}:{raw_tname}" if ev.get("is_subagent") else raw_tname
        if etype == "tool_start":
            details = str(ev.get("tool_input", ""))[:120]
        else:
            dur = ev.get("duration_ms")
            status = ev.get("status", "ok")
            details = f"status={status}" + (f", {dur}ms" if dur is not None else "")
            if ev.get("error"):
                err_text = str(ev["error"])
                if len(err_text) > 160:
                    err_text = err_text[:157].rstrip() + "..."
                details += f" | error={err_text}"
        table.add_row(_esc(ts), _esc(etype), _esc(tname), _esc(details))

    console.print(table)


def print_usage(console: Console, trace_file: Path, session_id: str) -> None:
    summary = summarize_session_usage(trace_file)
    totals = summary["totals"]
    turns = summary["turns"]
    if not turns:
        if totals.get("subagent_tokens", 0) > 0:
            console.print(
                f"[dim]No completed top-level turns yet · sub-agent usage: "
                f"{totals['subagent_tokens']:,} tokens "
                f"({totals['input_tokens']:,} in · {totals['output_tokens']:,} out).[/dim]"
            )
        else:
            console.print("[dim]No token usage recorded for this session yet.[/dim]")
        return

    table = _styled_table(f"Token Usage — {_esc(session_id)}")
    table.add_column("Turn", justify="right", style="dim")
    table.add_column("Time", style="dim")
    table.add_column("Cycles", justify="right")
    table.add_column("Input", justify="right")
    table.add_column("Output", justify="right")
    table.add_column("Cache Read", justify="right", style="dim")
    table.add_column("Total", justify="right", style="bold")

    for t in turns:
        ts = str(t.get("timestamp", ""))[11:19]
        cyc = str(t["cycles"]) if t.get("cycles") is not None else "-"
        table.add_row(
            str(t["turn"]),
            _esc(ts),
            _esc(cyc),
            f"{t['input_tokens']:,}",
            f"{t['output_tokens']:,}",
            f"{t['cache_read_tokens']:,}",
            f"{t['total_tokens']:,}",
        )

    table.add_section()
    table.add_row(
        "Sum",
        f"{totals['turn_count']} turns",
        "",
        f"{totals['input_tokens']:,}",
        f"{totals['output_tokens']:,}",
        f"{totals['cache_read_tokens']:,}",
        f"{totals['total_tokens']:,}",
        style="bold green",
    )
    console.print(table)
    if totals["latest_context_size"] is not None:
        sub_note = (
            f" · includes {totals['subagent_tokens']:,} researcher sub-agent tokens"
            if totals.get("subagent_tokens", 0) > 0
            else ""
        )
        console.print(
            f"[dim]Latest context size: {totals['latest_context_size']:,} tokens{sub_note}[/dim]"
        )
    elif totals.get("subagent_tokens", 0) > 0:
        console.print(
            f"[dim]Includes {totals['subagent_tokens']:,} researcher sub-agent tokens[/dim]"
        )


def print_reset_preview(
    console: Console,
    data_dir: Path,
    counts: ResetCounts,
    scope: ResetScope,
) -> None:
    """Display a clear summary of what will be deleted and preserved before resetting."""
    titles: dict[ResetScope, tuple[str, str]] = {
        "personal": ("Reset Personal Data", "yellow"),
        "kb": ("Reset Personal Data + Knowledge Base", "yellow"),
        "all": ("Reset All Local Data", "red"),
    }
    title, border_style = titles[scope]

    history_suffix = ", CLI history" if counts["cli_history"] else ""
    delete_lines = [
        f"  • Personal memory: {counts['conditions']} condition(s), "
        f"{counts['plans']} plan(s), {counts['checkins']} check-in(s)",
        f"  • Chat & logs: {counts['sessions']} session(s), "
        f"{counts['traces']} trace file(s){history_suffix}",
    ]
    if scope in ("kb", "all"):
        delete_lines.append(
            f"  • Knowledge Base: {counts['kb_topics']} topic KB(s) "
            f"({counts['kb_files']} file(s)), {counts['exercise_cards']} exercise card(s)"
        )
    if scope == "all":
        delete_lines.append(
            f"  • Caches & channels: {counts['papers']} cached paper(s), "
            f"{counts['videos']} cached video(s), trusted YouTube channels (re-seeded to defaults)"
        )

    keep_lines: list[str] = []
    if scope == "personal":
        keep_lines.append(
            f"  • Knowledge Base: {counts['kb_topics']} topic KB(s), "
            f"{counts['exercise_cards']} exercise card(s)"
        )
        keep_lines.append(
            f"  • Caches & channels: {counts['papers']} cached paper(s), "
            f"{counts['videos']} cached video(s), {counts['trusted_channels']} trusted channel(s)"
        )
    elif scope == "kb":
        keep_lines.append(
            f"  • Caches & channels: {counts['papers']} cached paper(s), "
            f"{counts['videos']} cached video(s), {counts['trusted_channels']} trusted channel(s)"
        )
    else:
        keep_lines.append("  • Nothing (default trusted YouTube channels will be re-seeded)")

    lines = [
        f"[bold]Data directory:[/bold] {_esc(data_dir)}",
        "",
        "[bold red]Will delete:[/bold red]",
        *delete_lines,
        "",
        "[bold green]Will keep:[/bold green]",
        *keep_lines,
    ]
    console.print(Panel("\n".join(lines), title=title, border_style=border_style))
