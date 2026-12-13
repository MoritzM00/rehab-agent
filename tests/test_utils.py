"""Unit tests for shared utility modules (fs permissions, identifiers, timestamps)."""

from __future__ import annotations

import stat
from pathlib import Path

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
