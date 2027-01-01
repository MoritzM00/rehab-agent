"""Opt-in OpenAlex Works discovery client for filling PubMed coverage gaps.

Access requirements:
- Disabled by default (`OPENALEX_ENABLED=false`).
- Uses the public OpenAlex Works API (`https://api.openalex.org/works`).
- Optional `OPENALEX_MAILTO` (polite pool) and `OPENALEX_API_KEY` are kept out of
  traces, logs, and repr output.
- Sends only anonymized clinical search concepts (never patient details or user refs).
- OpenAlex records are discovery leads only; every candidate must be verified through
  the existing cache/PubMed/Crossref bibliographic path before clinical attribution.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal

import httpx

from rehab_agent.clients.http import (
    MAX_JSON_RESPONSE_BYTES,
    BudgetExhaustedError,
    CancelSignal,
    RequestBudget,
    check_cancel_signal,
    http_get_bounded,
    sleep_with_cancel,
)
from rehab_agent.clients.literature.parsers import (
    MAX_RETRY_AFTER_SECONDS,
    _parse_retry_after,
)
from rehab_agent.tools.responses import format_http_error, redact_secrets
from rehab_agent.utils.identifiers import parse_identifier, parse_pmcid

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
DEFAULT_OPENALEX_MAX_RETRIES = 2
DEFAULT_OPENALEX_BACKOFF_SECONDS = 0.5
RETRYABLE_OPENALEX_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_OPENALEX_SELECT_FIELDS = (
    "id,ids,doi,title,publication_year,type,type_crossref,"
    "is_retracted,open_access,primary_location,best_oa_location"
)
_PUBMED_TAG_RE = re.compile(r"\[[^\]]+\]")
_WS_RE = re.compile(r"\s+")

OpenAlexStatus = Literal["ok", "disabled", "budget_exhausted", "error"]


@dataclass(frozen=True)
class OpenAlexCandidate:
    """Normalized OpenAlex discovery lead prior to bibliographic verification."""

    openalex_id: str
    pmid: str | None
    doi: str | None
    pmcid: str | None
    title: str
    pub_year: str
    work_type: str
    is_preprint: bool = False
    is_retracted: bool = False
    missing_pub_type: bool = False
    oa_status: str = ""
    is_oa: bool = False
    oa_url: str = ""
    landing_page_url: str = ""

    @property
    def access_hints(self) -> list[str]:
        hints: list[str] = []
        if self.oa_status:
            hints.append(f"openalex_oa:{self.oa_status}")
        elif self.is_oa:
            hints.append("openalex_oa:open")
        if self.pmcid:
            hints.append(f"openalex_pmcid:{self.pmcid}")
        return hints


@dataclass(frozen=True)
class OpenAlexSearchResult:
    """Structured result and telemetry for an OpenAlex Works search."""

    status: OpenAlexStatus
    query: str
    candidates: list[OpenAlexCandidate] = field(default_factory=list)
    requests: int = 0
    retries: int = 0
    latency_ms: float = 0.0
    error: str | None = None


def sanitize_openalex_query(raw_query: str) -> str:
    """Strip PubMed field tags and normalize whitespace for an anonymized OpenAlex query."""
    cleaned = _PUBMED_TAG_RE.sub(" ", raw_query)
    cleaned = cleaned.replace('"', " ").replace("(", " ").replace(")", " ")
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned


def _parse_work_item(item: Mapping[str, object]) -> OpenAlexCandidate | None:
    openalex_id = str(item.get("id") or "").strip()
    ids_obj = item.get("ids")
    ids_map = ids_obj if isinstance(ids_obj, Mapping) else {}

    pmid: str | None = None
    raw_pmid = str(ids_map.get("pmid") or "").strip()
    if raw_pmid:
        parsed_pmid = parse_identifier(raw_pmid)
        if parsed_pmid is not None and parsed_pmid[0] == "pmid":
            pmid = parsed_pmid[1]

    doi: str | None = None
    for raw_doi_candidate in (item.get("doi"), ids_map.get("doi")):
        raw_doi = str(raw_doi_candidate or "").strip()
        if not raw_doi:
            continue
        parsed_doi = parse_identifier(raw_doi)
        if parsed_doi is not None and parsed_doi[0] == "doi":
            doi = parsed_doi[1]
            break

    pmcid: str | None = None
    raw_pmcid = str(ids_map.get("pmcid") or "").strip()
    if raw_pmcid:
        pmcid = parse_pmcid(raw_pmcid)

    title = str(item.get("title") or "").strip()
    raw_year = item.get("publication_year")
    pub_year = (
        str(raw_year)
        if isinstance(raw_year, int) and not isinstance(raw_year, bool) and 1900 <= raw_year <= 2100
        else ""
    )

    raw_type = str(item.get("type") or "").strip().lower()
    raw_crossref_type = str(item.get("type_crossref") or "").strip().lower()
    work_type = raw_type or raw_crossref_type
    missing_pub_type = not bool(work_type) or work_type in {"other", "unknown"}

    primary_loc = item.get("primary_location")
    primary_map = primary_loc if isinstance(primary_loc, Mapping) else {}
    primary_source = primary_map.get("source")
    source_map = primary_source if isinstance(primary_source, Mapping) else {}
    source_type = str(source_map.get("type") or "").strip().lower()

    is_preprint = (
        raw_type == "preprint"
        or raw_crossref_type == "posted-content"
        or (source_type == "repository" and raw_type in {"", "preprint", "posted-content"})
    )
    is_retracted = bool(item.get("is_retracted", False))

    oa_obj = item.get("open_access")
    oa_map = oa_obj if isinstance(oa_obj, Mapping) else {}
    oa_status = str(oa_map.get("oa_status") or "").strip().lower()
    is_oa = bool(oa_map.get("is_oa", False))
    oa_url = str(oa_map.get("oa_url") or "").strip()

    best_oa = item.get("best_oa_location")
    best_oa_map = best_oa if isinstance(best_oa, Mapping) else {}
    if not oa_url:
        oa_url = str(best_oa_map.get("landing_page_url") or "").strip()
    landing_page_url = str(primary_map.get("landing_page_url") or "").strip()

    if not openalex_id and not pmid and not doi and not title:
        return None

    return OpenAlexCandidate(
        openalex_id=openalex_id,
        pmid=pmid,
        doi=doi,
        pmcid=pmcid,
        title=title,
        pub_year=pub_year,
        work_type=work_type,
        is_preprint=is_preprint,
        is_retracted=is_retracted,
        missing_pub_type=missing_pub_type,
        oa_status=oa_status,
        is_oa=is_oa,
        oa_url=oa_url,
        landing_page_url=landing_page_url,
    )


class OpenAlexClient:
    """Opt-in OpenAlex Works discovery client with shared budget and secret masking."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        api_key: str | None = None,
        mailto: str | None = None,
        http_client: httpx.Client | None = None,
        max_retries: int = DEFAULT_OPENALEX_MAX_RETRIES,
        retry_backoff_seconds: float | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        cancel_signal: CancelSignal | None = None,
        budget: RequestBudget | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._api_key = (api_key or "").strip() or None
        self._mailto = (mailto or "").strip() or None
        self._http_client = http_client
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff_seconds = (
            max(0.0, float(retry_backoff_seconds))
            if retry_backoff_seconds is not None
            else (0.0 if http_client is not None else DEFAULT_OPENALEX_BACKOFF_SECONDS)
        )
        self._sleep_fn = sleep_fn
        self._clock = clock
        self._cancel_signal = cancel_signal
        self._budget = budget

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def secrets(self) -> tuple[str | None, ...]:
        return (self._api_key, self._mailto)

    def __repr__(self) -> str:
        return (
            f"OpenAlexClient(enabled={self._enabled!r}, "
            f"has_api_key={bool(self._api_key)!r}, has_mailto={bool(self._mailto)!r})"
        )

    @contextmanager
    def _client(self):
        if self._http_client is not None:
            yield self._http_client
            return
        headers = {
            "User-Agent": (
                f"rehab-agent/0.1.0 (mailto:{self._mailto})"
                if self._mailto
                else "rehab-agent/0.1.0"
            )
        }
        with httpx.Client(timeout=15.0, headers=headers, follow_redirects=False) as client:
            yield client

    def _build_params(self, query: str, per_page: int) -> dict[str, str | int]:
        params: dict[str, str | int] = {
            "search": query,
            "per-page": per_page,
            "select": _OPENALEX_SELECT_FIELDS,
        }
        if self._mailto:
            params["mailto"] = self._mailto
        if self._api_key:
            params["api_key"] = self._api_key
        return params

    def search_works(
        self,
        query: str,
        *,
        max_results: int = 5,
    ) -> OpenAlexSearchResult:
        """Search OpenAlex Works for anonymized clinical concepts when enabled."""
        clean_query = sanitize_openalex_query(query)
        if not self._enabled:
            return OpenAlexSearchResult(status="disabled", query=clean_query)
        if not clean_query:
            return OpenAlexSearchResult(status="ok", query="")

        limit = max(1, min(int(max_results), 10))
        started = self._clock()
        requests_made = 0
        retries_made = 0
        params = self._build_params(clean_query, limit)

        try:
            with self._client() as client:
                last_resp: httpx.Response | None = None
                for attempt in range(self._max_retries + 1):
                    check_cancel_signal(self._cancel_signal, "OpenAlex request cancelled.")
                    if self._budget is not None:
                        self._budget.consume(is_retry=attempt > 0, label="OpenAlex request")
                    requests_made += 1
                    if attempt > 0:
                        retries_made += 1
                    try:
                        resp = http_get_bounded(
                            client,
                            OPENALEX_WORKS_URL,
                            params=params,
                            max_bytes=MAX_JSON_RESPONSE_BYTES,
                            label="OpenAlex JSON response",
                        )
                    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                        if attempt < self._max_retries:
                            delay = min(
                                self._retry_backoff_seconds * (2**attempt),
                                MAX_RETRY_AFTER_SECONDS,
                            )
                            sleep_with_cancel(
                                delay,
                                sleep_fn=self._sleep_fn,
                                cancel_signal=self._cancel_signal,
                            )
                            continue
                        raise

                    last_resp = resp
                    if (
                        resp.status_code in RETRYABLE_OPENALEX_STATUS_CODES
                        and attempt < self._max_retries
                    ):
                        retry_after = _parse_retry_after(resp)
                        delay = (
                            retry_after
                            if retry_after is not None
                            else min(
                                self._retry_backoff_seconds * (2**attempt),
                                MAX_RETRY_AFTER_SECONDS,
                            )
                        )
                        sleep_with_cancel(
                            delay,
                            sleep_fn=self._sleep_fn,
                            cancel_signal=self._cancel_signal,
                        )
                        continue

                    resp.raise_for_status()
                    payload = resp.json()
                    raw_results = payload.get("results") if isinstance(payload, Mapping) else None
                    candidates: list[OpenAlexCandidate] = []
                    if isinstance(raw_results, list):
                        for item in raw_results:
                            if isinstance(item, Mapping):
                                parsed = _parse_work_item(item)
                                if parsed is not None:
                                    candidates.append(parsed)
                    elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return OpenAlexSearchResult(
                        status="ok",
                        query=clean_query,
                        candidates=candidates,
                        requests=requests_made,
                        retries=retries_made,
                        latency_ms=round(elapsed_ms, 2),
                    )

                assert last_resp is not None
                last_resp.raise_for_status()
        except BudgetExhaustedError as exc:
            elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
            return OpenAlexSearchResult(
                status="budget_exhausted",
                query=clean_query,
                requests=requests_made,
                retries=retries_made,
                latency_ms=round(elapsed_ms, 2),
                error=redact_secrets(str(exc), secrets=self.secrets),
            )
        except (httpx.HTTPError, ValueError, json.JSONDecodeError, OSError) as exc:
            elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
            raw_err = format_http_error(exc) if isinstance(exc, httpx.HTTPError) else str(exc)
            return OpenAlexSearchResult(
                status="error",
                query=clean_query,
                requests=requests_made,
                retries=retries_made,
                latency_ms=round(elapsed_ms, 2),
                error=redact_secrets(raw_err or type(exc).__name__, secrets=self.secrets),
            )

        elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
        return OpenAlexSearchResult(
            status="error",
            query=clean_query,
            requests=requests_made,
            retries=retries_made,
            latency_ms=round(elapsed_ms, 2),
            error="OpenAlex search did not return a response.",
        )
