"""Tests for bounded HTTP decompression and local paper_cache fallback in candidate search."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import httpx

from rehab_agent.clients.http import http_get_bounded
from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.clients.youtube import YouTubeClient
from rehab_agent.storage.db import RehabDatabase
from rehab_agent.tools.research.pipeline.search import run_candidate_search


def test_http_get_bounded_handles_gzip_without_decoding_error() -> None:
    """http_get_bounded must not double-decompress gzip responses (regression for DecodingError)."""
    payload = json.dumps({"esearchresult": {"idlist": ["39045713"]}}).encode("utf-8")
    compressed = gzip.compress(payload)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=compressed,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "Content-Length": str(len(compressed)),
            },
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        resp = http_get_bounded(
            client,
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            max_bytes=1024 * 1024,
            label="PubMed ESearch response",
        )

    assert resp.status_code == 200
    assert "content-encoding" not in {k.lower() for k in resp.headers}
    assert resp.json() == {"esearchresult": {"idlist": ["39045713"]}}


def test_run_candidate_search_falls_back_to_local_cached_papers(tmp_path: Path) -> None:
    """When live PubMed search fails, run_candidate_search still surfaces cached local papers."""
    db = RehabDatabase(tmp_path / "rehab.db")
    db.init_db()
    db.cache_paper(
        {
            "pmid": "39045713",
            "doi": "10.1136/bjsports-2024-100001",
            "title": "Dutch multidisciplinary guideline on anterior knee pain: patellar tendinopathy.",
            "authors": "van der Vlist AC",
            "journal": "Br J Sports Med",
            "pub_year": "2025",
            "pub_types": "Practice Guideline",
            "abstract": "Progressive tendon loading and heavy slow resistance for patellar tendinopathy.",
            "url": "https://pubmed.ncbi.nlm.nih.gov/39045713/",
        }
    )

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("simulated PubMed outage", request=request)

    with httpx.Client(transport=httpx.MockTransport(failing_handler)) as http_client:
        lit_client = LiteratureClient(db, http_client=http_client, max_retries=0)
        yt_client = YouTubeClient(db, api_key=None, http_client=http_client)
        res = run_candidate_search(
            lit_client=lit_client,
            yt_client=yt_client,
            pubmed_queries=["patellar tendinopathy rehabilitation"],
            youtube_query="",
            preferred_youtube_channels=(),
            user_paper_refs=(),
            user_video_refs=(),
            topic="patellar tendinopathy",
        )

    assert any("failed" in w for w in res.warnings)
    assert [p.citation for p in res.papers] == ["PMID:39045713"]
