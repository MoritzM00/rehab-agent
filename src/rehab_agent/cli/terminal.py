"""Terminal widgets, Rich Markdown streaming, prompt_toolkit setup, and session helpers."""

from __future__ import annotations

import re
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.spinner import Spinner

from rehab_agent.config import Settings
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.utils.fs import ensure_private_file, touch_private_file

_SESSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")

SLASH_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("/context", "", "Show saved diagnoses, latest plans, and recent check-ins in SQLite"),
    ("/kb", "", "List saved Topic Knowledge Base Markdown files and freshness status"),
    ("/usage", "", "Show per-turn and cumulative token usage for the current session"),
    ("/traces", "", "Show recent tool-call traces for the current session"),
    ("/sessions", "", "List saved local conversation sessions"),
    ("/resume", "<name>", "Resume an existing saved conversation session"),
    ("/new", "[name]", "Start a fresh session (optionally with a custom name)"),
    ("/help", "", "Show this help table"),
    ("/quit", "", "Exit rehab-agent"),
)

PROMPT_STYLE = Style.from_dict(
    {
        "prompt": "bold ansigreen",
        "bottom-toolbar": "noreverse ansibrightblack",
        "bottom-toolbar.text": "noreverse ansibrightblack",
        "bottom-toolbar.key": "noreverse bold ansicyan",
        "completion-menu": "bg:#1e293b #e2e8f0",
        "completion-menu.completion.current": "bg:#0ea5e9 #0f172a bold",
        "completion-menu.meta.completion": "bg:#1e293b #94a3b8",
        "completion-menu.meta.completion.current": "bg:#0284c7 #f8fafc",
    }
)


@dataclass
class SessionState:
    """Mutable state for the active interactive CLI session."""

    session_id: str
    agent: Any
    trace_hook: SimpleTraceHook
    session_tokens: int = 0
    context_size: int | None = None


class RichMarkdownStreamHandler:
    """Strands callback_handler that streams Markdown live inside a Rich Live viewport.

    Displays a Thinking spinner before the first token and while tools run. Uses
    ``transient=True`` and ``vertical_overflow="ellipsis"`` so streaming never glitches on
    responses taller than the terminal; when the turn completes, the full Markdown is printed
    once into scrollback.
    """

    def __init__(self, console: Console) -> None:
        self._console = console
        self._live: Live | None = None
        self._buffer: list[str] = []

    @staticmethod
    def _thinking_spinner() -> Spinner:
        return Spinner("dots", text="[cyan]Thinking...[/cyan]")

    @contextmanager
    def turn(self) -> Generator[None, None, None]:
        self._buffer = []
        with Live(
            self._thinking_spinner(),
            console=self._console,
            refresh_per_second=12,
            transient=True,
            vertical_overflow="ellipsis",
        ) as live:
            self._live = live
            try:
                yield
            finally:
                self._live = None
                self._buffer = []

    def __call__(self, **kwargs: Any) -> None:
        if self._live is None:
            return

        event = kwargs.get("event")
        tool_use = (
            event.get("contentBlockStart", {}).get("start", {}).get("toolUse")
            if isinstance(event, dict)
            else None
        )
        if tool_use:
            preamble = "".join(self._buffer).strip()
            if preamble:
                self._console.print(Markdown(preamble))
                self._buffer = []
            self._live.update(self._thinking_spinner())
            return

        data = kwargs.get("data")
        if isinstance(data, str) and data:
            self._buffer.append(data)
            self._live.update(Markdown("".join(self._buffer)))


class PrivateFileHistory(FileHistory):
    """FileHistory wrapper that enforces owner-only (0600) permissions on disk."""

    def __init__(self, path: Path) -> None:
        self._path = path
        ensure_private_file(path)
        super().__init__(str(path))

    def store_string(self, string: str) -> None:
        is_new = not self._path.exists()
        if is_new:
            touch_private_file(self._path)
        super().store_string(string)
        if is_new:
            ensure_private_file(self._path)


class SlashCommandCompleter(Completer):
    """Tab-completes slash commands and saved session names for /resume."""

    def __init__(self, sessions_dir: Path) -> None:
        self._sessions_dir = sessions_dir

    def get_completions(self, document: Document, complete_event: Any) -> Iterable[Completion]:
        text = document.text_before_cursor
        if not text.startswith("/"):
            return

        if " " not in text:
            lowered = text.lower()
            for cmd, arg_hint, description in SLASH_COMMANDS:
                if cmd.startswith(lowered):
                    display = f"{cmd} {arg_hint}".strip()
                    yield Completion(
                        cmd,
                        start_position=-len(text),
                        display=display,
                        display_meta=description,
                    )
            return

        cmd_part, _, arg_part = text.partition(" ")
        if cmd_part.lower() == "/resume":
            prefix = arg_part.lstrip()
            for session_id in list_saved_sessions(self._sessions_dir):
                if session_id.startswith(prefix):
                    yield Completion(
                        session_id,
                        start_position=-len(prefix),
                        display_meta="saved session",
                    )


def build_key_bindings() -> KeyBindings:
    """Create key bindings where Alt+Enter or Ctrl+J inserts a newline."""
    kb = KeyBindings()

    @kb.add("escape", "enter")
    @kb.add("c-j")
    def _insert_newline(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    return kb


def default_session_id() -> str:
    """Generate a timestamped default session ID."""
    return f"session-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def sanitize_session_id(raw: str) -> str:
    """Normalize a user-supplied session name into a filesystem-safe identifier."""
    cleaned = _SESSION_SAFE_RE.sub("-", raw.strip()).strip("-")
    return cleaned or default_session_id()


def list_saved_sessions(sessions_dir: Path) -> list[str]:
    """List saved local conversation session IDs sorted alphabetically."""
    if not sessions_dir.exists():
        return []
    session_ids: list[str] = []
    for entry in sorted(sessions_dir.iterdir()):
        if entry.is_dir() and entry.name.startswith("session_"):
            session_ids.append(entry.name.removeprefix("session_"))
        elif entry.is_dir():
            session_ids.append(entry.name)
    return session_ids


def resolve_trace_file(traces_dir: Path, session: str | None) -> tuple[str, Path] | None:
    """Resolve a session's trace JSONL file, defaulting to the most recently updated trace."""
    if not traces_dir.exists():
        return None
    if session is not None:
        sid = sanitize_session_id(session)
        candidate = traces_dir / f"trace_{sid}.jsonl"
        return (sid, candidate) if candidate.is_file() else None

    candidates = [p for p in traces_dir.glob("trace_*.jsonl") if p.is_file()]
    if not candidates:
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    sid = latest.stem.removeprefix("trace_")
    return sid, latest


def create_prompt_session(
    settings: Settings,
    state: SessionState,
) -> PromptSession[str]:
    """Create a prompt_toolkit session with private history, completion, and status bar."""

    def _bottom_toolbar() -> FormattedText:
        parts: list[tuple[str, str]] = [
            ("class:bottom-toolbar.key", f" {state.session_id} "),
            ("class:bottom-toolbar.text", f"· {settings.gemini_model_id} "),
        ]
        if state.context_size is not None:
            parts.append(("class:bottom-toolbar.text", f"· ctx: {state.context_size:,} tok "))
        if state.session_tokens > 0:
            parts.append(("class:bottom-toolbar.text", f"· total: {state.session_tokens:,} tok "))
        parts.append(
            (
                "class:bottom-toolbar.text",
                "· Tab: complete · Alt+Enter/Ctrl+J: newline · /help",
            )
        )
        return FormattedText(parts)

    return PromptSession(
        history=PrivateFileHistory(settings.history_path),
        completer=SlashCommandCompleter(settings.sessions_dir),
        complete_while_typing=True,
        key_bindings=build_key_bindings(),
        bottom_toolbar=_bottom_toolbar,
        style=PROMPT_STYLE,
    )
