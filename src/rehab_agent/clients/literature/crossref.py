"""Crossref metadata fallback for DOIs without a matching PubMed record."""

from __future__ import annotations

from urllib.parse import quote

import httpx

from rehab_agent.clients.http import (
    MAX_JSON_RESPONSE_BYTES,
    CancelSignal,
    RequestBudget,
    check_cancel_signal,
    check_response_size,
)
from rehab_agent.clients.literature.parsers import _parse_crossref_work
from rehab_agent.storage.models import PaperRecord

CROSSREF_WORKS_URL = "https://api.crossref.org/works/"


def fetch_work(
    client: httpx.Client,
    doi: str,
    cancel_signal: CancelSignal | None,
    *,
    budget: RequestBudget | None = None,
) -> PaperRecord | None:
    check_cancel_signal(cancel_signal, "Crossref request cancelled.")
    if budget is not None:
        budget.consume(is_retry=False, label="Crossref request")
    encoded_doi = quote(doi, safe="")
    cr_resp = client.get(f"{CROSSREF_WORKS_URL}{encoded_doi}")
    if cr_resp.status_code == 404:
        return None
    cr_resp.raise_for_status()
    check_response_size(cr_resp, max_bytes=MAX_JSON_RESPONSE_BYTES, label="Crossref JSON response")
    cr_payload = cr_resp.json()
    if not isinstance(cr_payload, dict):
        return None
    return _parse_crossref_work(cr_payload, doi)
