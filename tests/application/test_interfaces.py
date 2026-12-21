"""Contracts shared by the CLI and the local web UI."""

import ast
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


def test_web_does_not_import_cli() -> None:
    web = Path(__file__).parents[2] / "src/rehab_agent/web"
    for path in web.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                modules = [f"{node.module or ''}.{alias.name}" for alias in node.names]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                assert not (module + ".").startswith("rehab_agent.cli."), path
