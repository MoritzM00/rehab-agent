"""Offline unit tests for the Rich + prompt_toolkit REPL and terminal widgets."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import to_formatted_text
from rich.console import Console

from rehab_agent.cli.repl import run_repl
from rehab_agent.cli.sessions import sanitize_session_id
from rehab_agent.cli.terminal import (
    AgentCallable,
    PrivateFileHistory,
    SessionState,
    SlashCommandCompleter,
    build_key_bindings,
    create_prompt_session,
)
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.storage.kb import TopicKnowledgeBase
from rehab_agent.tracing import SimpleTraceHook


def test_private_file_history_enforces_0600_permissions(tmp_path: Path) -> None:
    history_path = tmp_path / ".cli_history"
    history = PrivateFileHistory(history_path)
    history.append_string("shoulder rehab check-in")

    assert history_path.exists()
    assert (history_path.stat().st_mode & 0o777) == 0o600

    # Reloading should preserve entries and tighten loose permissions.
    history_path.chmod(0o644)
    reloaded = PrivateFileHistory(history_path)
    assert (history_path.stat().st_mode & 0o777) == 0o600
    assert list(reloaded.load_history_strings()) == ["shoulder rehab check-in"]


def test_slash_command_completer(tmp_path: Path) -> None:
    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "session_shoulder-rehab").mkdir(parents=True)
    (sessions_dir / "session_knee-rehab").mkdir(parents=True)

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir(parents=True)
    (kb_dir / "rotator-cuff-tendinopathy.md").write_text("# Shoulder\n", encoding="utf-8")
    (kb_dir / "knee-osteoarthritis.md").write_text("# Knee\n", encoding="utf-8")
    (kb_dir / ".kb-hidden.md").write_text("hidden\n", encoding="utf-8")

    db = RehabDatabase(tmp_path / "rehab.db")
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Loads posterior cuff.",
        cues=["Keep elbow tucked"],
    )

    completer = SlashCommandCompleter(sessions_dir, kb_dir, db=db)
    event = CompleteEvent()

    # Non-slash text yields no completions.
    prose = list(completer.get_completions(Document("hello world"), event))
    assert prose == []

    # Typing "/" suggests all slash commands.
    all_cmds = [c.text for c in completer.get_completions(Document("/"), event)]
    assert "/help" in all_cmds
    assert "/kb" in all_cmds
    assert "/channels" in all_cmds
    assert "/resume" in all_cmds
    assert "/quit" in all_cmds

    # Prefix filtering on slash command.
    u_cmds = [c.text for c in completer.get_completions(Document("/u"), event)]
    assert u_cmds == ["/usage"]

    # "/resume " suggests saved sessions.
    resumes = [c.text for c in completer.get_completions(Document("/resume "), event)]
    assert resumes == ["knee-rehab", "shoulder-rehab"]

    # "/resume sh" filters saved sessions.
    filtered = [c.text for c in completer.get_completions(Document("/resume sh"), event)]
    assert filtered == ["shoulder-rehab"]

    # "/kb " suggests saved KB slugs (ignoring hidden temp files).
    kb_all = [c.text for c in completer.get_completions(Document("/kb "), event)]
    assert kb_all == ["knee-osteoarthritis", "rotator-cuff-tendinopathy"]

    # "/kb RO" filters KB slugs case-insensitively.
    kb_filtered = [c.text for c in completer.get_completions(Document("/kb RO"), event)]
    assert kb_filtered == ["rotator-cuff-tendinopathy"]

    # "/exercises " suggests saved exercise card slugs.
    ex_all = [c.text for c in completer.get_completions(Document("/exercises "), event)]
    assert ex_all == ["side-lying-external-rotation"]
    ex_filtered = [c.text for c in completer.get_completions(Document("/exercises side"), event)]
    assert ex_filtered == ["side-lying-external-rotation"]


def test_key_bindings_register_multiline_shortcuts() -> None:
    bindings = build_key_bindings()
    bound_keys = [binding.keys for binding in bindings.bindings]
    assert any(
        str(k[0]) == "Keys.Escape" and str(k[1]) == "Keys.ControlM"
        for k in bound_keys
        if len(k) == 2
    )
    assert any(str(k[0]) == "Keys.ControlJ" for k in bound_keys if len(k) == 1)


def test_sanitize_session_id() -> None:
    assert sanitize_session_id("  left shoulder! ") == "left-shoulder"
    assert sanitize_session_id("///").startswith("session-")


def test_run_repl_commands_agent_turn_and_resume(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path,
    )
    settings.ensure_dirs()
    (settings.sessions_dir / "session_saved-shoulder").mkdir()

    console = Console(record=True, force_terminal=False)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)

    created_sessions: list[str] = []

    def make_fake_agent(session_id: str) -> tuple[AgentCallable, SimpleTraceHook]:
        created_sessions.append(session_id)
        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=settings.traces_dir,
            console=console,
            show_in_cli=True,
        )

        def _fake_agent(prompt: str) -> str:
            if prompt == "boom":
                raise RuntimeError("simulated error")
            mock_metrics = SimpleNamespace(
                latest_agent_invocation=SimpleNamespace(
                    usage={
                        "inputTokens": 200,
                        "outputTokens": 50,
                        "totalTokens": 250,
                        "cacheReadInputTokens": 0,
                    },
                    cycles=[SimpleNamespace()],
                ),
                latest_context_size=200,
            )
            hook.on_after_invocation(
                cast(
                    Any,
                    SimpleNamespace(
                        result=SimpleNamespace(stop_reason="end_turn", metrics=mock_metrics)
                    ),
                )
            )
            return f"**Reply** for `{session_id}`: {prompt}"

        return _fake_agent, hook

    initial_agent, initial_hook = make_fake_agent("init-session")
    state = SessionState(
        session_id="init-session",
        agent=initial_agent,
        trace_hook=initial_hook,
    )

    scripted_inputs = iter(
        [
            "/help",
            "/channels",
            "/channels add Barbell Medicine @BarbellMedicine",
            "/channels remove @BarbellMedicine",
            "/sessions",
            "/resume",
            "/resume does-not-exist",
            "/resume saved-shoulder",
            "How should I load my shoulder?",
            "boom",
            "/new fresh-knee",
            "/unknown",
            "/quit",
        ]
    )

    run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=make_fake_agent,
        read_input=lambda: next(scripted_inputs),
    )

    output = console.export_text()
    assert "CLI Commands" in output
    assert "Trusted YouTube Channels" in output
    assert "Saved trusted channel: Barbell Medicine (@BarbellMedicine)" in output
    assert "Removed trusted channel: @BarbellMedicine" in output
    assert "saved-shoulder" in output
    assert "Session 'does-not-exist' not found" in output
    assert "Resumed session: saved-shoulder" in output
    assert "Reply for saved-shoulder: How should I load my shoulder?" in output
    assert "tokens: 200 in" in output
    assert "ctx: 200" in output
    assert "Error running agent: simulated error" in output
    assert "Started fresh session: fresh-knee" in output
    assert "Unknown command '/unknown'" in output
    assert "Goodbye!" in output
    assert created_sessions == ["init-session", "saved-shoulder", "saved-shoulder", "fresh-knee"]
    assert state.session_id == "fresh-knee"
    assert state.session_tokens == 0
    assert state.context_size is None


def test_bottom_toolbar_displays_context_size_and_total_tokens(tmp_path: Path) -> None:
    settings = Settings(gemini_api_key="test-key", gemini_model_id="gemini-test", data_dir=tmp_path)
    settings.ensure_dirs()
    hook = SimpleTraceHook(session_id="shoulder", traces_dir=settings.traces_dir, console=Console())
    state = SessionState(
        session_id="shoulder",
        agent=lambda _: "",
        trace_hook=hook,
        session_tokens=1500,
        context_size=820,
    )
    prompt_session = create_prompt_session(settings, state)
    rendered = "".join(item[1] for item in to_formatted_text(prompt_session.bottom_toolbar))
    assert "shoulder" in rendered
    assert "ctx: 820 tok" in rendered
    assert "total: 1,500 tok" in rendered


def test_run_repl_handles_eof_cleanly(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path,
    )
    settings.ensure_dirs()
    console = Console(record=True, force_terminal=False)
    db = RehabDatabase(settings.db_path)
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    hook = SimpleTraceHook(session_id="s1", traces_dir=settings.traces_dir, console=console)
    state = SessionState(session_id="s1", agent=lambda _: "", trace_hook=hook)

    def _raise_eof() -> str:
        raise EOFError

    run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=lambda sid: (lambda _: "", hook),
        read_input=_raise_eof,
    )

    assert "Goodbye!" in console.export_text()


def test_run_repl_kb_list_view_and_missing(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="test-key",
        gemini_model_id="gemini-test",
        data_dir=tmp_path,
    )
    settings.ensure_dirs()
    console = Console(record=True, force_terminal=False)
    db = RehabDatabase(settings.db_path)
    db.cache_paper(
        {
            "pmid": "32456789",
            "doi": "10.2519/jospt.2020.9123",
            "title": "Subacromial Pain Syndrome Clinical Practice Guideline",
            "authors": "Diercks R et al.",
            "journal": "JOSPT",
            "pub_year": "2020",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive exercise therapy is first-line treatment.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/32456789/",
        }
    )
    kb = TopicKnowledgeBase(db, settings.kb_dir)
    kb.save_topic(
        topic="Rotator Cuff Tendinopathy",
        body_md="## Load Principles\n\nGradual isometric and isotonic loading.",
        cited_sources=["PMID:32456789"],
    )
    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Strengthens infraspinatus safely.",
        cues=["Keep elbow tucked with a towel"],
    )

    hook = SimpleTraceHook(session_id="s-kb", traces_dir=settings.traces_dir, console=console)
    state = SessionState(session_id="s-kb", agent=lambda _: "", trace_hook=hook)
    inputs = iter(
        [
            "/kb",
            "/kb rotator-cuff-tendinopathy",
            "/kb does-not-exist",
            "/exercises",
            "/exercises side-lying-external-rotation",
            "/exercises missing-move",
            "/search infraspinatus",
            "/search",
            "/quit",
        ]
    )

    run_repl(
        console=console,
        settings=settings,
        db=db,
        kb=kb,
        state=state,
        create_agent_for_session=lambda sid: (lambda _: "", hook),
        read_input=lambda: next(inputs),
    )

    output = console.export_text()
    assert "Topic Knowledge Bases" in output
    assert "Load Principles" in output
    assert "Gradual isometric and isotonic loading." in output
    assert "Topic Knowledge Base 'does-not-exist' not found" in output
    assert "Exercise Cards" in output
    assert "Side-Lying External Rotation" in output
    assert "Keep elbow tucked with a towel" in output
    assert "Exercise Card 'missing-move' not found" in output
    assert "Local Knowledge Search: 'infraspinatus'" in output
    assert "Usage: /search <query>" in output
