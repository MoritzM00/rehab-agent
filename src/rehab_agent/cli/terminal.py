"""Interactive terminal widgets, Rich Markdown streaming, and prompt_toolkit setup."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.spinner import Spinner

from rehab_agent.cli.render import SLASH_COMMANDS
from rehab_agent.cli.sessions import list_saved_sessions
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.utils.fs import ensure_private_file, touch_private_file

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


AgentCallable = Callable[[str], object]


@dataclass
class SessionState:
    """Mutable state for the active interactive CLI session."""

    session_id: str
    agent: AgentCallable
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

    def __init__(self, console: Console, *, update_interval_seconds: float = 0.08) -> None:
        self._console = console
        self._update_interval = max(0.0, float(update_interval_seconds))
        self._lock = threading.Lock()
        self._live: Live | None = None
        self._buffer: list[str] = []
        self._last_render: float = 0.0

    @staticmethod
    def _thinking_spinner() -> Spinner:
        return Spinner("dots", text="[cyan]Thinking...[/cyan]")

    @contextmanager
    def turn(self) -> Generator[None, None, None]:
        with self._lock:
            self._buffer = []
            self._last_render = 0.0
        with Live(
            self._thinking_spinner(),
            console=self._console,
            refresh_per_second=12,
            transient=True,
            vertical_overflow="ellipsis",
        ) as live:
            with self._lock:
                self._live = live
            try:
                yield
            finally:
                # Clear the bounded live preview before Live.stop() forces
                # vertical_overflow="visible" and refreshes; otherwise responses
                # taller than the terminal overflow into scrollback before
                # restore_cursor() can erase them, duplicating the final print.
                with self._lock:
                    live.update("", refresh=True)
                    self._live = None
                    self._buffer = []
                    self._last_render = 0.0

    def __call__(self, **kwargs: object) -> None:
        with self._lock:
            if self._live is None:
                return

            event = kwargs.get("event")
            tool_use: object = None
            if isinstance(event, dict):
                cbs = event.get("contentBlockStart")
                if isinstance(cbs, dict):
                    start = cbs.get("start")
                    if isinstance(start, dict):
                        tool_use = start.get("toolUse")
            if tool_use:
                preamble = "".join(self._buffer).strip()
                if preamble:
                    self._console.print(Markdown(preamble))
                    self._buffer = []
                self._last_render = 0.0
                self._live.update(self._thinking_spinner())
                return

            data = kwargs.get("data")
            if isinstance(data, str) and data:
                self._buffer.append(data)
                now = time.monotonic()
                if self._last_render == 0.0 or (now - self._last_render) >= self._update_interval:
                    self._live.update(Markdown("".join(self._buffer)))
                    self._last_render = now
            elif (kwargs.get("complete") is True or kwargs.get("force_stop") is True) and (
                self._buffer
            ):
                self._live.update(Markdown("".join(self._buffer)))
                self._last_render = time.monotonic()


class PrivateFileHistory(FileHistory):
    """FileHistory wrapper that enforces owner-only (0600) permissions on disk."""

    def __init__(self, path: Path) -> None:
        self._path = path
        ensure_private_file(path)
        super().__init__(str(path))

    def store_string(self, string: str) -> None:
        if not self._path.exists():
            touch_private_file(self._path)
        super().store_string(string)


def _list_kb_slugs(kb_dir: Path | None) -> list[str]:
    if kb_dir is None or not kb_dir.exists():
        return []
    return sorted(
        entry.stem
        for entry in kb_dir.iterdir()
        if entry.is_file() and entry.suffix == ".md" and not entry.name.startswith(".")
    )


class SlashCommandCompleter(Completer):
    """Tab-completes slash commands, session names (/resume), KB slugs (/kb), and exercises (/exercises)."""

    def __init__(
        self,
        sessions_dir: Path,
        kb_dir: Path | None = None,
        db: RehabDatabase | None = None,
    ) -> None:
        self._sessions_dir = sessions_dir
        self._kb_dir = kb_dir
        self._db = db

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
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
        cmd_lower = cmd_part.lower()
        prefix = arg_part.lstrip()
        lowered_prefix = prefix.lower()
        if cmd_lower == "/resume":
            try:
                saved_sessions = list_saved_sessions(self._sessions_dir)
            except Exception:
                return
            for session_id in saved_sessions:
                if session_id.lower().startswith(lowered_prefix):
                    yield Completion(
                        session_id,
                        start_position=-len(prefix),
                        display_meta="saved session",
                    )
        elif cmd_lower == "/kb":
            try:
                kb_slugs = _list_kb_slugs(self._kb_dir)
            except Exception:
                return
            for slug in kb_slugs:
                if slug.lower().startswith(lowered_prefix):
                    yield Completion(
                        slug,
                        start_position=-len(prefix),
                        display_meta="topic KB",
                    )
        elif cmd_lower == "/exercises" and self._db is not None:
            try:
                cards = self._db.list_exercise_cards()
            except Exception:
                return
            for card in cards:
                if card["slug"].lower().startswith(lowered_prefix):
                    yield Completion(
                        card["slug"],
                        start_position=-len(prefix),
                        display_meta=card["body_area"] or "exercise card",
                    )


def build_key_bindings() -> KeyBindings:
    """Create key bindings where Alt+Enter or Ctrl+J inserts a newline."""
    kb = KeyBindings()

    @kb.add("escape", "enter")
    @kb.add("c-j")
    def _insert_newline(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    return kb


def create_prompt_session(
    settings: Settings,
    state: SessionState,
    *,
    db: RehabDatabase | None = None,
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
        completer=SlashCommandCompleter(settings.sessions_dir, settings.kb_dir, db=db),
        complete_while_typing=True,
        key_bindings=build_key_bindings(),
        bottom_toolbar=_bottom_toolbar,
        style=PROMPT_STYLE,
    )
