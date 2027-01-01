"""Shared NCBI request limits, retries and HTTP client lifecycle."""

from __future__ import annotations

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager

import httpx

from rehab_agent.clients.http import (
    MAX_PMC_XML_BYTES,
    CancelSignal,
    NcbiThrottle,
    RequestBudget,
    check_cancel_signal,
    http_get_bounded,
)
from rehab_agent.clients.literature.parsers import (
    MAX_RETRY_AFTER_SECONDS,
    _parse_retry_after,
)

PUBMED_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
# NCBI E-utilities enforces 3 requests/sec without an API key; space requests slightly above 1/3 s.
DEFAULT_NCBI_MIN_INTERVAL_SECONDS = 0.35
DEFAULT_NCBI_MAX_RETRIES = 2
DEFAULT_NCBI_BACKOFF_SECONDS = 0.5
RETRYABLE_NCBI_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class NcbiTransport:
    """Reuse a single throttle across PubMed and PMC requests."""

    def __init__(
        self,
        *,
        ncbi_email: str | None = None,
        http_client: httpx.Client | None = None,
        min_request_interval: float | None = None,
        max_retries: int = DEFAULT_NCBI_MAX_RETRIES,
        retry_backoff_seconds: float | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_signal: CancelSignal | None = None,
        budget: RequestBudget | None = None,
    ) -> None:
        self.ncbi_email = ncbi_email
        self._http_client = http_client
        self._budget = budget
        self._min_request_interval = (
            max(0.0, float(min_request_interval))
            if min_request_interval is not None
            else (0.0 if http_client is not None else DEFAULT_NCBI_MIN_INTERVAL_SECONDS)
        )
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff_seconds = (
            max(0.0, float(retry_backoff_seconds))
            if retry_backoff_seconds is not None
            else (0.0 if http_client is not None else DEFAULT_NCBI_BACKOFF_SECONDS)
        )
        self._cancel_signal = cancel_signal
        self._throttle = NcbiThrottle(
            min_request_interval=self._min_request_interval,
            use_global=(http_client is None and min_request_interval is None),
            sleep_fn=sleep_fn,
            cancel_signal=cancel_signal,
        )
        self._headers = {
            "User-Agent": (
                f"rehab-agent/0.1.0 (mailto:{ncbi_email})" if ncbi_email else "rehab-agent/0.1.0"
            )
        }

    def get(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, str | int],
        max_bytes: int = MAX_PMC_XML_BYTES,
        label: str = "NCBI HTTP response",
    ) -> httpx.Response:
        last_resp: httpx.Response | None = None
        for attempt in range(self._max_retries + 1):
            check_cancel_signal(self._cancel_signal, "PubMed request cancelled.")
            if self._budget is not None:
                self._budget.consume(is_retry=attempt > 0, label=label)
            self._throttle.wait_for_slot()
            try:
                resp = http_get_bounded(
                    client, url, params=params, max_bytes=max_bytes, label=label
                )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                if attempt < self._max_retries:
                    delay = min(self._retry_backoff_seconds * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                    self._throttle.backoff(delay)
                    continue
                raise

            last_resp = resp
            if resp.status_code in RETRYABLE_NCBI_STATUS_CODES and attempt < self._max_retries:
                retry_after = _parse_retry_after(resp)
                delay = (
                    retry_after
                    if retry_after is not None
                    else min(self._retry_backoff_seconds * (2**attempt), MAX_RETRY_AFTER_SECONDS)
                )
                self._throttle.backoff(delay)
                continue
            resp.raise_for_status()
            return resp
        assert last_resp is not None
        last_resp.raise_for_status()
        return last_resp

    @contextmanager
    def client(self) -> Generator[httpx.Client]:
        if self._http_client is not None:
            yield self._http_client
            return
        with httpx.Client(timeout=15.0, headers=self._headers, follow_redirects=False) as client:
            yield client

    def params(self, extra: dict[str, str | int]) -> dict[str, str | int]:
        params: dict[str, str | int] = {"tool": "rehab-agent", **extra}
        if self.ncbi_email:
            params["email"] = self.ncbi_email
        return params
