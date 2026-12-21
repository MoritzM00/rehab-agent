"""Local uvicorn launcher for the rehab-agent web chat UI."""

from __future__ import annotations

import threading
import webbrowser
from urllib.parse import urlencode

import uvicorn
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from rehab_agent.application.sessions import sanitize_session_id
from rehab_agent.config import load_settings
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.web.app import create_web_app
from rehab_agent.web.security import LAN_HOST_SENTINEL

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Return True when the bind address is restricted to the local machine."""
    return host.strip().lower().strip("[]") in _LOOPBACK_HOSTS


def build_web_url(host: str, port: int, session: str | None = None) -> str:
    """Construct a clickable browser URL for the local web UI."""
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    base = f"http://{display_host}:{port}/"
    if session:
        query = urlencode({"session": sanitize_session_id(session)})
        return f"{base}?{query}"
    return base


def allowed_hosts_for_bind(host: str) -> tuple[str, ...]:
    """Compute allowed HTTP Host headers for the configured uvicorn bind address."""
    cleaned = host.strip().lower().strip("[]")
    if cleaned in ("0.0.0.0", "::", ""):
        return ("127.0.0.1", "localhost", "::1", LAN_HOST_SENTINEL)
    if cleaned in _LOOPBACK_HOSTS:
        return ("127.0.0.1", "localhost", "::1")
    return ("127.0.0.1", "localhost", "::1", cleaned)


def start_web_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    session: str | None = None,
    open_browser: bool = True,
) -> None:
    """Initialize local storage, create the FastAPI app, and run uvicorn."""
    console = Console()
    settings = load_settings()
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)

    app = create_web_app(
        settings=settings,
        db=db,
        allowed_hosts=allowed_hosts_for_bind(host),
    )
    url = build_web_url(host, port, session=session)

    lines = [
        f"[bold]URL:[/bold]      [cyan]{escape(url)}[/cyan]",
        f"[bold]Model:[/bold]    {escape(settings.gemini_model_id)}",
        f"[bold]Data Dir:[/bold] {escape(str(settings.data_dir))}",
        "[dim]Sessions & memory are shared live with the CLI. Press Ctrl+C to stop.[/dim]",
    ]
    if not settings.gemini_api_key:
        lines.append(
            "[yellow]Warning: GEMINI_API_KEY is not set in .env — chat requests will fail until configured.[/yellow]"
        )
    if not is_loopback_host(host):
        lines.append(
            "[bold red]Security warning:[/bold red] [yellow]Binding to a non-loopback host "
            f"({escape(host)}) exposes local health data on your network without authentication.[/yellow]"
        )

    console.print(
        Panel(
            "\n".join(lines),
            title="Rehab Agent Web UI (Local-First)",
            border_style="cyan",
        )
    )

    timer: threading.Timer | None = None
    if open_browser:
        timer = threading.Timer(0.8, webbrowser.open, args=(url,))
        timer.daemon = True
        timer.start()

    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        if timer is not None:
            timer.cancel()
