"""Contracts shared by the CLI and the local web UI."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

from rehab_agent.application.commands import SLASH_COMMANDS, parse_channels_add_args
from rehab_agent.application.sessions import list_saved_sessions, validate_lookup_session_id
from rehab_agent.cli import render, slash
from rehab_agent.web.commands import WEB_SLASH_COMMANDS


def test_command_catalog_and_parser() -> None:
    assert render.SLASH_COMMANDS == SLASH_COMMANDS
    assert WEB_SLASH_COMMANDS == tuple(item for item in SLASH_COMMANDS if item[0] != "/quit")
    assert slash.parse_channels_add_args is parse_channels_add_args
    assert parse_channels_add_args(["Exercise", "Lab", "@lab"]) == ("Exercise Lab", "@lab")
    with pytest.raises(ValueError):
        parse_channels_add_args(["@lab"])


def test_lookup_and_saved_names(tmp_path: Path) -> None:
    for name in ("session_b", "session_a", "session_?", "session_", "other"):
        (tmp_path / name).mkdir()
    assert list_saved_sessions(tmp_path) == ["a", "b"]
    assert validate_lookup_session_id("a b") == "a-b"
    assert validate_lookup_session_id("../") is None


def _imports_cli(source: str, package: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            parent = resolve_name("." * node.level + (node.module or ""), package)
            modules = [f"{parent}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        if any((module + ".").startswith("rehab_agent.cli.") for module in modules):
            return True
    return False


def test_web_does_not_import_cli() -> None:
    assert _imports_cli("from ..cli import render", "rehab_agent.web")
    assert _imports_cli("from .. import cli", "rehab_agent.web")
    src = Path(__file__).parents[2] / "src"
    for path in (src / "rehab_agent/web").rglob("*.py"):
        package = ".".join(path.parent.relative_to(src).parts)
        assert not _imports_cli(path.read_text(), package), path
