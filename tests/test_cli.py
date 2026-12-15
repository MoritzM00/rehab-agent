"""Offline unit tests for the Rich + prompt_toolkit CLI."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import to_formatted_text
from rich.console import Console
from typer.testing import CliRunner

from rehab_agent.agent import create_rehab_agent
from rehab_agent.cli import app, commands
from rehab_agent.cli.repl import run_repl
from rehab_agent.cli.sessions import sanitize_session_id
from rehab_agent.cli.terminal import (
    AgentCallable,
    PrivateFileHistory,
    RichMarkdownStreamHandler,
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


def test_typer_help_lists_subcommands() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in (
        "chat",
        "context",
        "kb",
        "exercises",
        "search",
        "channels",
        "sessions",
        "usage",
        "traces",
        "reset",
    ):
        assert cmd in result.output


def test_typer_offline_inspection_subcommands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "140")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    runner = CliRunner()

    # Empty state works cleanly without GEMINI_API_KEY.
    assert runner.invoke(app, ["context"]).exit_code == 0
    assert runner.invoke(app, ["kb"]).exit_code == 0
    assert runner.invoke(app, ["sessions"]).exit_code == 0
    assert runner.invoke(app, ["usage"]).exit_code == 0
    assert runner.invoke(app, ["traces"]).exit_code == 0

    # Seed DB condition, KB topic, saved session, and trace file.
    settings = Settings(gemini_api_key="", gemini_model_id="gemini-test", data_dir=tmp_path)
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    db.upsert_condition(
        diagnosis="Supraspinatus tendinopathy",
        body_area="shoulder",
        side="left",
    )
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
    topic_kb = TopicKnowledgeBase(db, settings.kb_dir)
    topic_kb.save_topic(
        topic="Rotator Cuff Tendinopathy",
        body_md="## Load Management\n\nUse graded isometric and isotonic loading.",
        cited_sources=["PMID:32456789"],
    )
    (settings.sessions_dir / "session_shoulder-rehab").mkdir()

    hook = SimpleTraceHook(
        session_id="shoulder-rehab",
        traces_dir=settings.traces_dir,
        console=Console(record=True),
        show_in_cli=False,
    )
    hook.on_before_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={
                    "toolUseId": "t1",
                    "name": "search_pubmed",
                    "input": {"query": "shoulder"},
                }
            ),
        )
    )
    hook.on_after_tool(
        cast(
            Any,
            SimpleNamespace(
                tool_use={"toolUseId": "t1", "name": "search_pubmed"},
                result={"status": "success", "content": [{"text": "ok"}]},
                exception=None,
                duration=0.125,
            ),
        )
    )
    hook.on_after_invocation(
        cast(
            Any,
            SimpleNamespace(
                result=SimpleNamespace(
                    stop_reason="end_turn",
                    metrics=SimpleNamespace(
                        latest_agent_invocation=SimpleNamespace(
                            usage={"inputTokens": 300, "outputTokens": 100, "totalTokens": 400},
                            cycles=[SimpleNamespace()],
                        ),
                        latest_context_size=300,
                    ),
                )
            ),
        )
    )

    ctx_res = runner.invoke(app, ["context"])
    assert ctx_res.exit_code == 0
    assert "Supraspinatus tendinopathy" in ctx_res.output

    kb_list = runner.invoke(app, ["kb"])
    assert kb_list.exit_code == 0
    assert "rotator-cuff-tendinopathy" in kb_list.output

    kb_show = runner.invoke(app, ["kb", "rotator-cuff-tendinopathy"])
    assert kb_show.exit_code == 0
    assert "Load Management" in kb_show.output

    kb_missing = runner.invoke(app, ["kb", "no-such-topic"])
    assert kb_missing.exit_code == 1

    kb_reindex = runner.invoke(app, ["kb", "--reindex"])
    assert kb_reindex.exit_code == 0
    assert "Rebuilt local FTS5 index" in kb_reindex.output

    db.upsert_exercise_card(
        name="Side-Lying External Rotation",
        body_area="shoulder",
        why_it_helps="Builds posterior rotator cuff endurance.",
        cues=["Pin elbow against ribs"],
        cited_sources=["PMID:32456789"],
    )
    ex_list = runner.invoke(app, ["exercises", "--area", "shoulder"])
    assert ex_list.exit_code == 0
    assert "side-lying-external-rotation" in ex_list.output

    ex_show = runner.invoke(app, ["exercises", "side-lying-external-rotation"])
    assert ex_show.exit_code == 0
    assert "Pin elbow against ribs" in ex_show.output

    ex_missing = runner.invoke(app, ["exercises", "no-such-exercise"])
    assert ex_missing.exit_code == 1

    search_res = runner.invoke(app, ["search", "isometric loading"])
    assert search_res.exit_code == 0
    assert "rotator-cuff-tendinopathy" in search_res.output

    search_bad_scope = runner.invoke(app, ["search", "shoulder", "--scope", "invalid"])
    assert search_bad_scope.exit_code == 1

    sess_res = runner.invoke(app, ["sessions"])
    assert sess_res.exit_code == 0
    assert "shoulder-rehab" in sess_res.output

    usage_res = runner.invoke(app, ["usage"])
    assert usage_res.exit_code == 0
    assert "shoulder-rehab" in usage_res.output
    assert "400" in usage_res.output

    usage_missing = runner.invoke(app, ["usage", "missing-session"])
    assert usage_missing.exit_code == 1

    traces_res = runner.invoke(app, ["traces", "shoulder-rehab"])
    assert traces_res.exit_code == 0
    assert "search_pubmed" in traces_res.output

    traces_missing = runner.invoke(app, ["traces", "missing-session"])
    assert traces_missing.exit_code == 1

    # Trusted YouTube channels CLI subcommands work offline.
    ch_list = runner.invoke(app, ["channels"])
    assert ch_list.exit_code == 0
    assert "E3 Rehab" in ch_list.output
    assert "Squat University" in ch_list.output
    assert "The Kneesovertoesguy" in ch_list.output

    ch_add = runner.invoke(
        app,
        [
            "channels",
            "add",
            "Barbell Medicine",
            "--handle",
            "@BarbellMedicine",
            "--focus",
            "Pain science",
        ],
    )
    assert ch_add.exit_code == 0
    assert "Barbell Medicine" in ch_add.output

    ch_rm = runner.invoke(app, ["channels", "remove", "Barbell Medicine"])
    assert ch_rm.exit_code == 0

    ch_rm_missing = runner.invoke(app, ["channels", "remove", "NoSuchChannel"])
    assert ch_rm_missing.exit_code == 1


def test_typer_root_and_chat_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str | None, bool]] = []

    def _fake_start_chat(*, session: str | None, no_trace_output: bool) -> None:
        calls.append((session, no_trace_output))

    monkeypatch.setattr(commands, "start_chat", _fake_start_chat)
    runner = CliRunner()

    assert runner.invoke(app, ["--session", "shoulder-rehab", "--no-trace-output"]).exit_code == 0
    assert runner.invoke(app, ["chat", "-s", "knee-rehab"]).exit_code == 0
    assert calls == [("shoulder-rehab", True), ("knee-rehab", False)]


def test_typer_chat_exits_nonzero_on_missing_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REHAB_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("rehab_agent.config.load_dotenv", lambda *args, **kwargs: False)

    runner = CliRunner()
    result = runner.invoke(app, ["chat"])
    assert result.exit_code == 1
    assert "Configuration error" in result.output


def test_rich_markdown_stream_handler_streams_and_flushes_preamble() -> None:
    console = Console(record=True, force_terminal=False)
    handler = RichMarkdownStreamHandler(console)

    # Calling outside a turn is a safe no-op.
    handler(data="ignored")

    with handler.turn():
        handler(data="Checking **PubMed** first.")
        handler(
            event={
                "contentBlockStart": {
                    "start": {"toolUse": {"name": "search_pubmed", "toolUseId": "t1"}}
                }
            }
        )
        handler(data="## Final Plan\n\n")
        handler(data="- Isometric holds")

    output = console.export_text()
    assert "Checking PubMed first." in output
    assert handler._live is None
    assert handler._buffer == []


def test_rich_markdown_stream_handler_clears_long_output_before_live_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    monkeypatch.setenv("TERM", "xterm-256color")
    buf = io.StringIO()
    console = Console(
        file=buf,
        force_terminal=True,
        width=80,
        height=16,
        color_system="truecolor",
    )
    handler = RichMarkdownStreamHandler(console)
    long_md = "\n\n".join(f"### Section {i}\nDetail paragraph {i}." for i in range(1, 25))

    with handler.turn():
        handler(data=long_md)

    # Live.stop() must not flush the overflowed tail ("Section 24") into scrollback;
    # the caller prints the full final Markdown once after the turn ends.
    assert "Section 24" not in buf.getvalue()


def test_create_rehab_agent_accepts_custom_callback_handler(tmp_path: Path) -> None:
    settings = Settings(gemini_api_key="test-key", gemini_model_id="gemini-test", data_dir=tmp_path)
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)
    console = Console(record=True)
    handler = RichMarkdownStreamHandler(console)

    agent, _ = create_rehab_agent(
        settings=settings,
        db=db,
        session_id="stream-test",
        console=console,
        callback_handler=handler,
    )
    assert agent.callback_handler is handler
