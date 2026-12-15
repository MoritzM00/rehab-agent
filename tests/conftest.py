"""Global offline test isolation fixtures and shared test helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from os import PathLike
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any, cast

import pytest
from dotenv import load_dotenv as _real_load_dotenv
from strands.session.file_session_manager import FileSessionManager
from strands.types.session import SessionAgent, SessionMessage

from rehab_agent.config import Settings
from rehab_agent.tracing import SimpleTraceHook
from rehab_agent.web.sessions import DEFAULT_AGENT_ID

_ISOLATED_ENV_VARS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GEMINI_MODEL_ID",
    "GEMINI_RESEARCH_MODEL_ID",
    "YOUTUBE_API_KEY",
    "NCBI_EMAIL",
    "REHAB_DATA_DIR",
)


def _isolated_load_dotenv(
    dotenv_path: str | PathLike[str] | None = None,
    *,
    stream: IO[str] | None = None,
    verbose: bool = False,
    override: bool = False,
    interpolate: bool = True,
    encoding: str | None = "utf-8",
) -> bool:
    """Prevent default .env auto-discovery during tests while preserving explicit env_path loads."""
    if dotenv_path is None and stream is None:
        return False
    return _real_load_dotenv(
        dotenv_path=dotenv_path,
        stream=stream,
        verbose=verbose,
        override=override,
        interpolate=interpolate,
        encoding=encoding,
    )


@pytest.fixture(autouse=True)
def _isolate_env_and_dotenv(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Ensure local developer environment variables and .env files never leak into offline tests."""
    for var in _ISOLATED_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("rehab_agent.config.load_dotenv", _isolated_load_dotenv)
    yield


@pytest.fixture
def make_web_settings() -> Callable[..., Settings]:
    """Factory fixture creating an isolated Settings object for web tests."""

    def _factory(tmp_path: Path, *, api_key: str = "test-key") -> Settings:
        settings = Settings(
            gemini_api_key=api_key,
            gemini_model_id="gemini-test-model",
            data_dir=tmp_path,
        )
        settings.ensure_dirs()
        return settings

    return _factory


@pytest.fixture
def seed_strands_session() -> Callable[[Path, Path, str], None]:
    """Factory fixture persisting a multi-cycle Strands session with toolUse/toolResult blocks."""

    def _seed(sessions_dir: Path, traces_dir: Path, session_id: str) -> None:
        manager = FileSessionManager(session_id=session_id, storage_dir=str(sessions_dir))
        manager.create_agent(
            session_id,
            SessionAgent(agent_id=DEFAULT_AGENT_ID, state={}, conversation_manager_state={}),
        )

        raw_messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [{"text": "My right shoulder hurts during overhead press."}],
            },
            {
                "role": "assistant",
                "content": [
                    {"text": "Let me check your saved rehab context first."},
                    {
                        "toolUse": {
                            "toolUseId": "tu-1",
                            "name": "get_patient_overview",
                            "input": {"include_inactive": False},
                        }
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": "tu-1",
                            "status": "success",
                            "content": [
                                {"text": '{"conditions": [{"diagnosis": "RC tendinopathy"}]}'}
                            ],
                        }
                    }
                ],
            },
            {
                "role": "assistant",
                "content": [
                    {"text": "## 1. Understanding What You Need to Do\nKeep pain <= 3/10."}
                ],
            },
        ]

        for idx, msg in enumerate(raw_messages):
            manager.create_message(
                session_id,
                DEFAULT_AGENT_ID,
                SessionMessage.from_message(cast(Any, msg), idx),
            )

        hook = SimpleTraceHook(
            session_id=session_id,
            traces_dir=traces_dir,
            show_in_cli=False,
        )
        hook.on_before_tool(
            cast(
                Any,
                SimpleNamespace(
                    tool_use={
                        "toolUseId": "tu-1",
                        "name": "get_patient_overview",
                        "input": {"include_inactive": False},
                    }
                ),
            )
        )
        hook.on_after_tool(
            cast(
                Any,
                SimpleNamespace(
                    tool_use={"toolUseId": "tu-1", "name": "get_patient_overview"},
                    duration=0.123,
                    result={"status": "success", "content": [{"text": "RC tendinopathy"}]},
                    exception=None,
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
                                usage={
                                    "inputTokens": 400,
                                    "outputTokens": 120,
                                    "totalTokens": 520,
                                },
                                cycles=[1, 2],
                            ),
                            latest_context_size=1200,
                        ),
                    )
                ),
            )
        )

    return _seed
