"""Per-session Web Agent caching, disk-change fingerprinting, and lock management."""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from rehab_agent.application.sessions import (
    DEFAULT_SESSION_AGENT_ID,
    DiskFingerprint,
    session_disk_fingerprint,
)
from rehab_agent.tracing import SimpleTraceHook

DEFAULT_AGENT_ID = DEFAULT_SESSION_AGENT_ID
DEFAULT_MAX_CACHED_AGENTS = 16


class WebAgentProtocol(Protocol):
    """Minimal async streaming contract implemented by Strands Agent and test doubles."""

    def stream_async(
        self,
        prompt: str,
        *,
        cancel_signal: threading.Event | None = None,
    ) -> AsyncIterator[object]: ...


WebAgentFactory = Callable[[str], tuple[WebAgentProtocol, SimpleTraceHook]]


@dataclass
class _CachedSessionAgent:
    agent: WebAgentProtocol
    trace_hook: SimpleTraceHook
    disk_fingerprint: DiskFingerprint


class WebSessionRuntime:
    """Caches per-session agents with LRU eviction, CLI-change detection, and stable locks."""

    def __init__(
        self,
        *,
        sessions_dir: Path,
        agent_factory: WebAgentFactory,
        max_cached_agents: int = DEFAULT_MAX_CACHED_AGENTS,
    ) -> None:
        self._sessions_dir = sessions_dir
        self._agent_factory = agent_factory
        self._max_cached_agents = max(1, int(max_cached_agents))
        self._entries: OrderedDict[str, _CachedSessionAgent] = OrderedDict()
        # Separate weak-ref lock table so LRU eviction / invalidation never replaces an active lock.
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._cache_lock = threading.Lock()

    def _is_session_locked(self, session_id: str) -> bool:
        lock = self._locks.get(session_id)
        return lock is not None and lock.locked()

    def _evict_if_needed(self, *, keep_session_id: str | None = None) -> None:
        """Evict oldest unlocked entries when cache exceeds max_cached_agents (caller holds lock)."""
        for sid in list(self._entries.keys()):
            if len(self._entries) <= self._max_cached_agents:
                break
            if sid != keep_session_id and not self._is_session_locked(sid):
                del self._entries[sid]

    def get_lock(self, session_id: str) -> asyncio.Lock:
        """Return a stable per-session asyncio.Lock that persists while any caller holds it."""
        with self._cache_lock:
            lock = self._locks.get(session_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[session_id] = lock
            return lock

    def get_or_create(self, session_id: str) -> tuple[WebAgentProtocol, SimpleTraceHook]:
        current_fp = session_disk_fingerprint(self._sessions_dir, session_id)
        with self._cache_lock:
            entry = self._entries.get(session_id)
            if entry is not None and entry.disk_fingerprint == current_fp:
                self._entries.move_to_end(session_id)
                return entry.agent, entry.trace_hook

        agent, trace_hook = self._agent_factory(session_id)

        with self._cache_lock:
            self._entries[session_id] = _CachedSessionAgent(
                agent=agent,
                trace_hook=trace_hook,
                disk_fingerprint=current_fp,
            )
            self._entries.move_to_end(session_id)
            self._evict_if_needed(keep_session_id=session_id)
        return agent, trace_hook

    def invalidate(self, session_id: str) -> None:
        """Drop a cached Agent so a cancelled or failed turn is never reused."""
        with self._cache_lock:
            self._entries.pop(session_id, None)

    def mark_updated(self, session_id: str) -> None:
        current_fp = session_disk_fingerprint(self._sessions_dir, session_id)
        with self._cache_lock:
            entry = self._entries.get(session_id)
            if entry is not None:
                entry.disk_fingerprint = current_fp
                self._entries.move_to_end(session_id)
