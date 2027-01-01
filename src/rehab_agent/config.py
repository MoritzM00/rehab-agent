"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from rehab_agent.utils.fs import ensure_private_dir

DEFAULT_GEMINI_MODEL_ID = "gemini-4-hydrogen"
DEFAULT_GEMINI_RESEARCH_MODEL_ID = "gemini-3.8-flash"


@dataclass(frozen=True)
class Settings:
    """Runtime settings for rehab-agent."""

    gemini_api_key: str = field(repr=False)
    gemini_model_id: str
    data_dir: Path
    gemini_research_model_id: str | None = None
    gemini_extractor_model_id: str | None = None
    ncbi_email: str | None = None
    youtube_api_key: str | None = field(default=None, repr=False)
    openalex_enabled: bool = False
    openalex_api_key: str | None = field(default=None, repr=False)
    openalex_mailto: str | None = field(default=None, repr=False)

    @property
    def research_model_id(self) -> str:
        """Model ID used by the Researcher sub-agent (defaults to DEFAULT_GEMINI_RESEARCH_MODEL_ID)."""
        return self.gemini_research_model_id or DEFAULT_GEMINI_RESEARCH_MODEL_ID

    @property
    def extractor_model_id(self) -> str:
        """Model ID used by the stateless source extractor (defaults to research_model_id)."""
        return self.gemini_extractor_model_id or self.research_model_id

    @property
    def db_path(self) -> Path:
        return self.data_dir / "rehab.db"

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def traces_dir(self) -> Path:
        return self.data_dir / "traces"

    @property
    def kb_dir(self) -> Path:
        return self.data_dir / "kb"

    @property
    def history_path(self) -> Path:
        return self.data_dir / ".cli_history"

    def ensure_dirs(self) -> None:
        """Create local storage directories with owner-only permissions (0700)."""
        for directory in (self.data_dir, self.sessions_dir, self.traces_dir, self.kb_dir):
            ensure_private_dir(directory)


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from .env and environment variables."""
    if env_path is not None:
        load_dotenv(dotenv_path=env_path, override=False)
    else:
        load_dotenv(override=False)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model_id = (
        os.getenv("GEMINI_MODEL_ID", DEFAULT_GEMINI_MODEL_ID).strip() or DEFAULT_GEMINI_MODEL_ID
    )
    research_model_id = (
        os.getenv("GEMINI_RESEARCH_MODEL_ID", DEFAULT_GEMINI_RESEARCH_MODEL_ID).strip()
        or DEFAULT_GEMINI_RESEARCH_MODEL_ID
    )
    extractor_model_id = os.getenv("GEMINI_EXTRACTOR_MODEL_ID", "").strip() or None
    raw_data_dir = os.getenv("REHAB_DATA_DIR", "./data").strip() or "./data"
    ncbi_email = os.getenv("NCBI_EMAIL", "").strip() or None
    youtube_api_key = os.getenv("YOUTUBE_API_KEY", "").strip() or None
    openalex_enabled = os.getenv("OPENALEX_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    openalex_api_key = os.getenv("OPENALEX_API_KEY", "").strip() or None
    openalex_mailto = os.getenv("OPENALEX_MAILTO", "").strip() or None

    return Settings(
        gemini_api_key=api_key,
        gemini_model_id=model_id,
        data_dir=Path(raw_data_dir).expanduser().resolve(),
        gemini_research_model_id=research_model_id,
        gemini_extractor_model_id=extractor_model_id,
        ncbi_email=ncbi_email,
        youtube_api_key=youtube_api_key,
        openalex_enabled=openalex_enabled,
        openalex_api_key=openalex_api_key,
        openalex_mailto=openalex_mailto,
    )
