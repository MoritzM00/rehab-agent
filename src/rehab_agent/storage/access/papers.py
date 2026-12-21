"""Database operations for papers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rehab_agent.storage.models import (
    PaperRecord,
    VideoRecord,
)
from rehab_agent.storage.repos import paper as paper_repo

if TYPE_CHECKING:
    from rehab_agent.storage.db import RehabDatabase


@dataclass(frozen=True)
class PapersAccess:
    db: RehabDatabase

    def cache(self, paper: PaperRecord) -> None:
        """Store or refresh a retrieved scientific paper in local SQLite cache."""
        with self.db._connect(immediate=True) as conn:
            paper_repo.cache_paper_in_conn(conn, paper)

    def get_cached(
        self, *, pmid: str | None = None, doi: str | None = None, pmcid: str | None = None
    ) -> PaperRecord | None:
        """Look up a cached paper by PMID, DOI, or PMCID."""
        with self.db._connect() as conn:
            return paper_repo.get_cached_paper_in_conn(conn, pmid=pmid, doi=doi, pmcid=pmcid)

    def resolve_verified_papers(
        self, identifiers: list[str]
    ) -> tuple[list[PaperRecord], list[str]]:
        """Return (verified_papers, unverified_raw_identifiers) using local paper_cache."""
        with self.db._connect() as conn:
            return paper_repo.resolve_verified_papers_in_conn(conn, identifiers)

    def resolve_verified_sources(
        self, identifiers: list[str]
    ) -> tuple[list[PaperRecord], list[VideoRecord], list[str]]:
        """Return (verified_papers, verified_videos, unverified_raw_identifiers)."""
        with self.db._connect() as conn:
            return paper_repo.resolve_verified_sources_in_conn(conn, identifiers)
