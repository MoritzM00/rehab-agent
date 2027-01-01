"""Offline unit tests for opt-in OpenAlex Works client and shared RequestBudget."""

from __future__ import annotations

import threading

import httpx
import pytest

from rehab_agent.clients.http import BudgetExhaustedError, OperationCancelledError, RequestBudget
from rehab_agent.clients.literature import (
    OPENALEX_WORKS_URL,
    LiteratureClient,
    OpenAlexClient,
    sanitize_openalex_query,
)
from rehab_agent.storage.db import RehabDatabase


def test_disabled_mode_makes_no_requests() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"results": []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = OpenAlexClient(enabled=False, http_client=http_client)

    result = client.search_works("shoulder impingement exercise")
    assert result.status == "disabled"
    assert result.candidates == []
    assert result.requests == 0
    assert result.retries == 0
    assert calls == 0


def test_sanitize_openalex_query_strips_pubmed_tags() -> None:
    cleaned = sanitize_openalex_query(
        '("shoulder impingement"[tiab] OR "rotator cuff"[MeSH]) AND guideline[pt]'
    )
    assert "[tiab]" not in cleaned
    assert "[MeSH]" not in cleaned
    assert "[pt]" not in cleaned
    assert "shoulder impingement" in cleaned


def test_search_works_parses_identifiers_preprints_retractions_and_hints() -> None:
    seen_params: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url).startswith(OPENALEX_WORKS_URL)
        seen_params.append(dict(req.url.params))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": "https://openalex.org/W1001",
                        "ids": {
                            "pmid": "https://pubmed.ncbi.nlm.nih.gov/40165544",
                            "doi": "https://doi.org/10.1000/cpg-2025",
                            "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9999999",
                        },
                        "doi": "https://doi.org/10.1000/cpg-2025",
                        "title": "Rotator cuff tendinopathy guideline",
                        "publication_year": 2025,
                        "type": "article",
                        "type_crossref": "journal-article",
                        "is_retracted": False,
                        "open_access": {
                            "is_oa": True,
                            "oa_status": "gold",
                            "oa_url": "https://example.org/oa/cpg",
                        },
                    },
                    {
                        "id": "https://openalex.org/W1002",
                        "ids": {"doi": "https://doi.org/10.1101/2025.01.01.preprint"},
                        "title": "Early preprint on shoulder loading",
                        "publication_year": 2025,
                        "type": "preprint",
                        "type_crossref": "posted-content",
                        "is_retracted": False,
                        "open_access": {"is_oa": True, "oa_status": "green"},
                    },
                    {
                        "id": "https://openalex.org/W1003",
                        "ids": {"doi": "https://doi.org/10.1000/retracted-1"},
                        "title": "Retracted study",
                        "publication_year": 2024,
                        "type": "article",
                        "is_retracted": True,
                    },
                    {
                        "id": "https://openalex.org/W1004",
                        "ids": {},
                        "title": "Unverifiable record with missing type",
                        "publication_year": 2023,
                        "type": "",
                        "type_crossref": "",
                    },
                ]
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = OpenAlexClient(
        enabled=True,
        api_key="oa-secret-key-999",
        mailto="researcher@example.org",
        http_client=http_client,
    )
    assert "oa-secret-key-999" not in repr(client)
    assert "researcher@example.org" not in repr(client)

    res = client.search_works("shoulder impingement[tiab]", max_results=5)
    assert res.status == "ok"
    assert res.requests == 1
    assert res.retries == 0
    assert len(res.candidates) == 4

    assert seen_params[0]["search"] == "shoulder impingement"
    assert seen_params[0]["mailto"] == "researcher@example.org"
    assert seen_params[0]["api_key"] == "oa-secret-key-999"

    first, second, third, fourth = res.candidates
    assert first.pmid == "40165544"
    assert first.doi == "10.1000/cpg-2025"
    assert first.pmcid == "PMC9999999"
    assert first.is_preprint is False
    assert first.is_retracted is False
    assert "openalex_oa:gold" in first.access_hints

    assert second.is_preprint is True
    assert second.doi == "10.1101/2025.01.01.preprint"

    assert third.is_retracted is True

    assert fourth.pmid is None
    assert fourth.doi is None
    assert fourth.missing_pub_type is True


def test_rate_limit_retries_and_masks_credentials_on_error() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, request=req)
        return httpx.Response(503, request=req)

    budget = RequestBudget(max_requests=5, max_seconds=30.0)
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = OpenAlexClient(
        enabled=True,
        api_key="super-secret-oa-key",
        mailto="private-contact@example.org",
        http_client=http_client,
        max_retries=1,
        sleep_fn=sleeps.append,
        budget=budget,
    )

    res = client.search_works("achilles tendinopathy")
    assert res.status == "error"
    assert res.requests == 2
    assert res.retries == 1
    assert sleeps == [1.0]
    assert budget.requests_used == 2
    assert budget.retries_used == 1
    assert res.error is not None
    assert "super-secret-oa-key" not in res.error
    assert "private-contact@example.org" not in res.error


def test_shared_budget_stops_openalex_on_request_and_time_limits(tmp_path) -> None:
    # Request limit shared across LiteratureClient (PubMed) and OpenAlexClient
    db = RehabDatabase(tmp_path / "rehab.db")

    def handler(req: httpx.Request) -> httpx.Response:
        if "esearch.fcgi" in str(req.url):
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        return httpx.Response(200, json={"results": []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    budget = RequestBudget(max_requests=1, max_seconds=30.0)
    lit = LiteratureClient(db, http_client=http_client, max_retries=0, budget=budget)
    oa = OpenAlexClient(enabled=True, http_client=http_client, max_retries=0, budget=budget)

    # First request consumes the single shared slot (PubMed high-evidence search)
    with pytest.raises(BudgetExhaustedError):
        # high_evidence_filter returns empty -> tries broad_fallback -> hits budget
        lit.search_pubmed("shoulder impingement", max_results=2)
    assert budget.requests_used == 1
    assert budget.exhausted_reason == "request_limit"

    # OpenAlex sees the same exhausted budget and makes 0 requests
    oa_res = oa.search_works("shoulder impingement")
    assert oa_res.status == "budget_exhausted"
    assert oa_res.requests == 0

    # Time limit using fake clock
    now = [100.0]
    time_budget = RequestBudget(max_requests=10, max_seconds=5.0, clock=lambda: now[0])
    oa_timed = OpenAlexClient(
        enabled=True, http_client=http_client, max_retries=0, budget=time_budget
    )
    now[0] = 106.0
    timed_res = oa_timed.search_works("shoulder impingement")
    assert timed_res.status == "budget_exhausted"
    assert time_budget.exhausted_reason == "time_limit"
    assert timed_res.requests == 0


def test_cancellation_aborts_before_request() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"results": []})

    cancel = threading.Event()
    cancel.set()
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = OpenAlexClient(enabled=True, http_client=http_client, cancel_signal=cancel)

    with pytest.raises(OperationCancelledError):
        client.search_works("rotator cuff tendinopathy")
    assert calls == 0
