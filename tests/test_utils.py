"""Tests for private filesystem permissions, canonical citations, timestamps, and test isolation."""

from __future__ import annotations

import stat
from pathlib import Path

from rehab_agent.config import load_settings
from rehab_agent.utils.fs import (
    append_private_line,
    ensure_private_dir,
    ensure_private_file,
    touch_private_file,
    write_private_file_atomic,
)
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    format_canonical_citation,
    parse_identifier,
    parse_youtube_timestamp,
    parse_youtube_video_ref,
)
from rehab_agent.utils.time import utc_now


def test_private_fs_helpers_enforce_owner_only_permissions(tmp_path: Path) -> None:
    private_dir = ensure_private_dir(tmp_path / "secure")
    assert stat.S_IMODE(private_dir.stat().st_mode) == 0o700

    touched = touch_private_file(private_dir / "history")
    assert stat.S_IMODE(touched.stat().st_mode) == 0o600
    touched.chmod(0o644)
    ensure_private_file(touched)
    assert stat.S_IMODE(touched.stat().st_mode) == 0o600

    log_file = private_dir / "trace.jsonl"
    append_private_line(log_file, '{"event":"start"}')
    append_private_line(log_file, '{"event":"end"}')
    assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
    assert log_file.read_text(encoding="utf-8").splitlines() == [
        '{"event":"start"}',
        '{"event":"end"}',
    ]

    md_file = private_dir / "nested" / "topic.md"
    write_private_file_atomic(md_file, "# Topic\n", prefix=".kb-")
    assert stat.S_IMODE(md_file.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(md_file.stat().st_mode) == 0o600
    assert md_file.read_text(encoding="utf-8") == "# Topic\n"


def test_format_canonical_citation_and_utc_now() -> None:
    assert format_canonical_citation(pmid="32456789", doi="10.1000/abc") == "PMID:32456789"
    assert format_canonical_citation(doi="10.1000/ABC") == "DOI:10.1000/abc"
    assert format_canonical_citation() == ""
    assert canonical_paper_url(pmid="32456789") == "https://pubmed.ncbi.nlm.nih.gov/32456789/"
    assert canonical_paper_url(doi="10.1000/ABC") == "https://doi.org/10.1000/abc"
    assert canonical_paper_url() == ""
    assert parse_identifier("") is None

    ts_sec = utc_now()
    ts_ms = utc_now(timespec="milliseconds")
    assert ts_sec.endswith("+00:00")
    assert "." in ts_ms and ts_ms.endswith("+00:00")


def test_conftest_isolates_env_while_allowing_explicit_env_path(tmp_path: Path) -> None:
    """Default load_settings() ignores developer .env, while explicit env_path still loads."""
    default_settings = load_settings()
    assert default_settings.gemini_api_key == ""

    env_file = tmp_path / "custom.env"
    env_file.write_text(
        f"GEMINI_API_KEY=explicit-test-key\nREHAB_DATA_DIR={tmp_path / 'data'}\n",
        encoding="utf-8",
    )
    loaded = load_settings(env_path=env_file)
    assert loaded.gemini_api_key == "explicit-test-key"
    assert loaded.data_dir == (tmp_path / "data").resolve()


def test_parse_youtube_timestamp_and_video_ref() -> None:
    assert parse_youtube_timestamp("90") == 90
    assert parse_youtube_timestamp("345s") == 345
    assert parse_youtube_timestamp("5m45s") == 345
    assert parse_youtube_timestamp("1h2m5s") == 3725
    assert parse_youtube_timestamp("5:45") == 345
    assert parse_youtube_timestamp("1:02:05") == 3725
    assert parse_youtube_timestamp("invalid") is None

    vid = "e3Vid000001"
    assert parse_youtube_video_ref(f"https://www.youtube.com/watch?v={vid}&t=345s") == (vid, 345)
    assert parse_youtube_video_ref(f"https://youtu.be/{vid}?t=5m45s") == (vid, 345)
    assert parse_youtube_video_ref(f"https://www.youtube.com/watch?v={vid}&start=120") == (vid, 120)
    assert parse_youtube_video_ref(f"YT:{vid}@345") == (vid, 345)
    assert parse_youtube_video_ref(f"YT:{vid}@5:45") == (vid, 345)
    assert parse_youtube_video_ref(f"YT:{vid}") == (vid, 0)
    assert parse_youtube_video_ref("not-a-video") is None


def test_identifier_boundaries_and_settings_repr_redaction(tmp_path: Path) -> None:
    from rehab_agent.config import Settings
    from rehab_agent.utils.identifiers import (
        extract_citations_from_text,
        parse_identifier,
        parse_youtube_video_id,
    )

    # Over-long IDs in URLs must not be silently truncated into fabricated IDs.
    assert parse_identifier("https://pubmed.ncbi.nlm.nih.gov/1234567890/") is None
    assert (
        extract_citations_from_text("https://youtu.be/dQw4w9WgXcQ123", include_youtube=True) == []
    )
    # YT:<id>@<timestamp> accepted by parse_youtube_video_id.
    assert parse_youtube_video_id("YT:dQw4w9WgXcQ@1m30s", allow_bare_id=True) == "dQw4w9WgXcQ"
    # Balanced closing parentheses in DOIs are preserved; unmatched trailing punctuation stripped.
    assert parse_identifier("10.1000/abc(1)") == ("doi", "10.1000/abc(1)")
    assert parse_identifier("(10.1000/abc(1)).") == ("doi", "10.1000/abc(1)")

    # Settings repr must never leak API keys.
    s = Settings(
        gemini_api_key="super-secret-gemini",
        gemini_model_id="gemini-test",
        data_dir=tmp_path,
        youtube_api_key="super-secret-yt",
    )
    rendered = repr(s)
    assert "super-secret-gemini" not in rendered
    assert "super-secret-yt" not in rendered
