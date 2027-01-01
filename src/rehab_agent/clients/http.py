"""Shared HTTP size-cap, safe XML parsing, and cancellation helpers for API clients."""

from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping

import httpx

MAX_JSON_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_PUBMED_XML_BYTES = 5 * 1024 * 1024
MAX_PMC_XML_BYTES = 15 * 1024 * 1024

_XML_ENTITY_DECL_RE = re.compile(r"<!ENTITY\b", re.IGNORECASE)


CancelSignal = threading.Event | Callable[[], threading.Event | None]


class OperationCancelledError(RuntimeError):
    """Raised when an active user cancel signal aborts an in-flight client operation."""


class BudgetExhaustedError(RuntimeError):
    """Raised when a shared provider request or time budget is exhausted."""


class ResponseTooLargeError(ValueError):
    """Raised when an external HTTP response exceeds the configured byte-size limit."""


class RequestBudget:
    """Thread-safe shared request count and wall-clock time limit across literature providers."""

    def __init__(
        self,
        *,
        max_requests: int = 20,
        max_seconds: float | None = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if max_seconds is not None and max_seconds <= 0:
            raise ValueError("max_seconds must be positive when provided")
        self.max_requests = int(max_requests)
        self.max_seconds = float(max_seconds) if max_seconds is not None else None
        self._clock = clock
        self._started_at = clock()
        self._lock = threading.Lock()
        self._requests_used = 0
        self._retries_used = 0
        self._exhausted_reason: str | None = None

    @property
    def requests_used(self) -> int:
        with self._lock:
            return self._requests_used

    @property
    def retries_used(self) -> int:
        with self._lock:
            return self._retries_used

    @property
    def exhausted_reason(self) -> str | None:
        with self._lock:
            return self._exhausted_reason

    def elapsed_seconds(self) -> float:
        return max(0.0, self._clock() - self._started_at)

    def remaining_requests(self) -> int:
        with self._lock:
            return max(0, self.max_requests - self._requests_used)

    def remaining_seconds(self) -> float | None:
        if self.max_seconds is None:
            return None
        return max(0.0, self.max_seconds - self.elapsed_seconds())

    def check_time(self, *, label: str = "Literature request") -> None:
        """Raise BudgetExhaustedError if the shared time limit has elapsed."""
        if self.max_seconds is not None and self.elapsed_seconds() >= self.max_seconds:
            with self._lock:
                self._exhausted_reason = "time_limit"
            raise BudgetExhaustedError(
                f"{label} stopped: shared time budget ({self.max_seconds:.1f}s) exhausted."
            )

    def consume(self, *, is_retry: bool = False, label: str = "Literature request") -> None:
        """Consume one request slot (including retries) or raise BudgetExhaustedError."""
        with self._lock:
            if self.max_seconds is not None and self.elapsed_seconds() >= self.max_seconds:
                self._exhausted_reason = "time_limit"
                raise BudgetExhaustedError(
                    f"{label} stopped: shared time budget ({self.max_seconds:.1f}s) exhausted."
                )
            if self._requests_used >= self.max_requests:
                self._exhausted_reason = "request_limit"
                raise BudgetExhaustedError(
                    f"{label} stopped: shared request budget ({self.max_requests}) exhausted."
                )
            self._requests_used += 1
            if is_retry:
                self._retries_used += 1


def resolve_cancel_signal(cancel_signal: CancelSignal | None) -> threading.Event | None:
    """Resolve either a static threading.Event or a dynamic per-turn provider."""
    if cancel_signal is None:
        return None
    if isinstance(cancel_signal, threading.Event):
        return cancel_signal
    return cancel_signal()


def check_cancel_signal(
    cancel_signal: CancelSignal | None,
    message: str = "Operation cancelled.",
) -> None:
    """Raise OperationCancelledError immediately if ``cancel_signal`` is set."""
    event = resolve_cancel_signal(cancel_signal)
    if event is not None and event.is_set():
        raise OperationCancelledError(message)


def sleep_with_cancel(
    delay: float,
    *,
    sleep_fn: Callable[[float], None],
    cancel_signal: CancelSignal | None,
) -> None:
    """Sleep for ``delay`` seconds while waking early if ``cancel_signal`` is set."""
    event = resolve_cancel_signal(cancel_signal)
    check_cancel_signal(event)
    if delay <= 0:
        return
    if event is not None and sleep_fn is time.sleep:
        if event.wait(delay):
            raise OperationCancelledError("Operation cancelled.")
        return
    sleep_fn(delay)
    check_cancel_signal(cancel_signal)


def http_get_bounded(
    client: httpx.Client,
    url: str,
    *,
    max_bytes: int,
    label: str = "HTTP response",
    params: Mapping[str, str | int] | None = None,
    headers: Mapping[str, str] | None = None,
) -> httpx.Response:
    """Perform a streaming GET that rejects and aborts responses exceeding ``max_bytes``."""
    with client.stream("GET", url, params=params, headers=headers) as resp:
        raw_len = resp.headers.get("Content-Length")
        if raw_len is not None:
            try:
                declared = int(raw_len.strip())
            except ValueError:
                declared = -1
            if declared > max_bytes:
                raise ResponseTooLargeError(
                    f"{label} exceeded maximum allowed size ({max_bytes} bytes)."
                )
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise ResponseTooLargeError(
                    f"{label} exceeded maximum allowed size ({max_bytes} bytes)."
                )
            chunks.append(chunk)
        body = b"".join(chunks)
        # resp.iter_bytes() already decompresses Content-Encoding; drop encoding/length
        # headers so httpx.Response does not attempt to decode already-decoded bytes.
        cleaned_headers = httpx.Headers(
            [
                (k, v)
                for k, v in resp.headers.multi_items()
                if k.lower() not in {"content-encoding", "content-length"}
            ]
        )
        return httpx.Response(
            status_code=resp.status_code,
            headers=cleaned_headers,
            content=body,
            request=resp.request,
        )


def check_response_size(
    resp: httpx.Response,
    *,
    max_bytes: int,
    label: str = "HTTP response",
) -> None:
    """Reject unexpectedly large HTTP responses to bound memory usage."""
    raw_len = resp.headers.get("Content-Length")
    if raw_len is not None:
        try:
            declared = int(raw_len.strip())
        except ValueError:
            declared = -1
        if declared > max_bytes:
            raise ResponseTooLargeError(
                f"{label} exceeded maximum allowed size ({max_bytes} bytes)."
            )
    if len(resp.content) > max_bytes:
        raise ResponseTooLargeError(f"{label} exceeded maximum allowed size ({max_bytes} bytes).")


def parse_xml_safely(
    xml_text: str,
    *,
    max_bytes: int = MAX_PUBMED_XML_BYTES,
    label: str = "XML response",
) -> ET.Element:
    """Parse XML with byte-size limits and entity-declaration rejection."""
    if len(xml_text.encode("utf-8")) > max_bytes:
        raise ResponseTooLargeError(f"{label} exceeded maximum allowed size ({max_bytes} bytes).")
    if _XML_ENTITY_DECL_RE.search(xml_text):
        raise ValueError(f"{label} contains forbidden XML entity declarations.")
    return ET.fromstring(xml_text)


_GLOBAL_NCBI_LOCK = threading.Lock()
_GLOBAL_NEXT_NCBI_SLOT: float = 0.0


class NcbiThrottle:
    """Thread-safe spacing and cooldown controller for NCBI E-utilities requests."""

    def __init__(
        self,
        *,
        min_request_interval: float,
        use_global: bool,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_signal: CancelSignal | None = None,
    ) -> None:
        self._min_interval = max(0.0, float(min_request_interval))
        self._use_global = use_global
        self._sleep_fn = sleep_fn
        self._cancel_signal = cancel_signal
        self._lock = threading.Lock()
        self._next_slot = 0.0

    def wait_for_slot(self) -> None:
        """Reserve the next NCBI request slot and sleep until it is due."""
        global _GLOBAL_NEXT_NCBI_SLOT
        check_cancel_signal(self._cancel_signal)
        if self._use_global:
            with _GLOBAL_NCBI_LOCK:
                now = time.monotonic()
                scheduled = max(now, _GLOBAL_NEXT_NCBI_SLOT)
                wait = scheduled - now
                _GLOBAL_NEXT_NCBI_SLOT = scheduled + self._min_interval
        else:
            with self._lock:
                now = time.monotonic()
                scheduled = max(now, self._next_slot)
                wait = scheduled - now
                self._next_slot = scheduled + self._min_interval
        if wait > 0:
            sleep_with_cancel(wait, sleep_fn=self._sleep_fn, cancel_signal=self._cancel_signal)

    def backoff(self, delay: float) -> None:
        """Advance shared cooldown so sibling threads back off, then sleep."""
        check_cancel_signal(self._cancel_signal)
        if delay <= 0:
            return
        global _GLOBAL_NEXT_NCBI_SLOT
        now = time.monotonic()
        target = now + delay
        if self._use_global:
            with _GLOBAL_NCBI_LOCK:
                _GLOBAL_NEXT_NCBI_SLOT = max(_GLOBAL_NEXT_NCBI_SLOT, target)
        else:
            with self._lock:
                self._next_slot = max(self._next_slot, target)

        sleep_with_cancel(delay, sleep_fn=self._sleep_fn, cancel_signal=self._cancel_signal)

        after = time.monotonic()
        if after < target:
            if self._use_global:
                with _GLOBAL_NCBI_LOCK:
                    if _GLOBAL_NEXT_NCBI_SLOT == target:
                        _GLOBAL_NEXT_NCBI_SLOT = after + self._min_interval
            else:
                with self._lock:
                    if self._next_slot == target:
                        self._next_slot = after + self._min_interval
