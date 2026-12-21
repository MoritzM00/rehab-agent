"""Server-sent events and per-turn cancellation for web chat."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import AsyncIterator, Mapping

import anyio
from fastapi import Request

from rehab_agent.tracing import summarize_session_usage
from rehab_agent.web.runtime import WebSessionRuntime
from rehab_agent.web.traces import SubagentParentTracker, trace_event_to_sse

logger = logging.getLogger(__name__)

_SSE_POLL_INTERVAL_SECONDS = 0.25
_SSE_KEEPALIVE_TICKS = 60  # 60 * 0.25s = 15s keep-alive interval
_PRODUCER_CANCEL_GRACE_SECONDS = 1.5
_PRODUCER_FORCE_CANCEL_WAIT_SECONDS = 0.25
_SAFE_STREAM_ERROR_MESSAGE = (
    "An error occurred while generating a response. Check server logs for details."
)


def _format_sse(event_name: str, payload: Mapping[str, object]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {event_name}\ndata: {encoded}\n\n"


async def _stop_producer(producer: asyncio.Task[None]) -> None:
    """Allow cooperative shutdown before cancelling, bounding both waits."""
    if producer.done():
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await producer
        return

    with anyio.CancelScope(shield=True):
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(asyncio.shield(producer), _PRODUCER_CANCEL_GRACE_SECONDS)
        if not producer.done():
            producer.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(
                    asyncio.shield(producer), _PRODUCER_FORCE_CANCEL_WAIT_SECONDS
                )


async def stream_chat(
    runtime: WebSessionRuntime, validated_id: str, prompt: str, request: Request
) -> AsyncIterator[str]:
    """Own the session lock from first iteration until the producer stops."""
    lock = runtime.get_lock(validated_id)
    if lock.locked():
        yield _format_sse(
            "error",
            {"message": "A response is already streaming for this session."},
        )
        return

    await lock.acquire()
    handed_off_lock = False
    try:
        try:
            agent, trace_hook = await asyncio.to_thread(runtime.get_or_create, validated_id)
        except ValueError as exc:
            yield _format_sse("error", {"message": str(exc)})
            return
        except Exception:
            logger.exception("Failed to initialize agent for session %s", validated_id)
            yield _format_sse("error", {"message": "Failed to initialize agent."})
            return

        loop = asyncio.get_running_loop()
        loop_thread_id = threading.get_ident()
        queue: asyncio.Queue[tuple[str, dict[str, object]] | None] = asyncio.Queue()
        cancel_signal = threading.Event()
        stop_reason: str | None = None
        turn_cancelled = False
        turn_failed = False
        stream_closed = False
        parent_tracker = SubagentParentTracker()

        def _push(event_name: str, payload: dict[str, object]) -> None:
            if stream_closed or cancel_signal.is_set():
                return
            item = (event_name, payload)
            if threading.get_ident() == loop_thread_id:
                queue.put_nowait(item)
            else:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, item)

        def _on_trace_event(payload: dict[str, object]) -> None:
            nonlocal stop_reason
            if (
                stream_closed
                or cancel_signal.is_set()
                or trace_hook.event_listener is not _on_trace_event
            ):
                return
            sse_event = trace_event_to_sse(payload, parent_tracker)
            if sse_event is not None:
                _push(sse_event[0], sse_event[1])
            elif payload.get("event") == "invocation_end" and not bool(
                payload.get("is_subagent", False)
            ):
                raw_stop = payload.get("stop_reason")
                if raw_stop:
                    stop_reason = str(raw_stop)

        trace_hook.event_listener = _on_trace_event
        trace_hook.active_cancel_signal = cancel_signal

        async def _produce() -> None:
            nonlocal stop_reason, turn_cancelled, turn_failed
            streamed_text = False
            final_text = ""
            try:
                async for event in agent.stream_async(prompt, cancel_signal=cancel_signal):
                    if not isinstance(event, dict):
                        continue
                    data = event.get("data")
                    if isinstance(data, str) and data:
                        streamed_text = True
                        await queue.put(("text_delta", {"text": data}))
                    if "result" in event and event["result"] is not None:
                        result_obj = event["result"]
                        raw_stop = getattr(result_obj, "stop_reason", None)
                        if raw_stop:
                            stop_reason = str(raw_stop)
                        final_text = str(result_obj).strip()

                if stream_closed or cancel_signal.is_set():
                    return

                if not streamed_text and final_text:
                    await queue.put(("text_delta", {"text": final_text}))

                # Allow cross-thread trace callbacks to flush before emitting done.
                await asyncio.sleep(0)

                if stream_closed or cancel_signal.is_set():
                    return

                await asyncio.to_thread(runtime.mark_updated, validated_id)
                usage = await asyncio.to_thread(summarize_session_usage, trace_hook.trace_file)
                await queue.put(
                    (
                        "done",
                        {
                            "session_id": validated_id,
                            "stop_reason": stop_reason or "end_turn",
                            "cancelled": cancel_signal.is_set(),
                            "usage": usage,
                        },
                    )
                )
            except asyncio.CancelledError:
                turn_cancelled = True
                cancel_signal.set()
                raise
            except Exception:
                turn_failed = True
                logger.exception("Web chat stream failed for session %s", validated_id)
                await queue.put(("error", {"message": _SAFE_STREAM_ERROR_MESSAGE}))
            finally:
                await queue.put(None)

        producer = asyncio.create_task(_produce())
        try:
            idle_ticks = 0
            while True:
                if await request.is_disconnected():
                    turn_cancelled = True
                    cancel_signal.set()
                    break
                try:
                    item = await asyncio.wait_for(
                        queue.get(),
                        timeout=_SSE_POLL_INTERVAL_SECONDS,
                    )
                except TimeoutError:
                    idle_ticks += 1
                    if idle_ticks >= _SSE_KEEPALIVE_TICKS:
                        idle_ticks = 0
                        yield ": keepalive\n\n"
                    continue
                idle_ticks = 0
                if item is None:
                    break
                event_name, payload = item
                yield _format_sse(event_name, payload)
        except (asyncio.CancelledError, GeneratorExit):
            turn_cancelled = True
            cancel_signal.set()
            raise
        finally:
            stream_closed = True
            if trace_hook.event_listener is _on_trace_event:
                trace_hook.event_listener = None
            if not producer.done():
                turn_cancelled = True
                cancel_signal.set()
            await _stop_producer(producer)

            if producer.done():
                if turn_cancelled or turn_failed or cancel_signal.is_set():
                    runtime.invalidate(validated_id)
                elif trace_hook.active_cancel_signal is cancel_signal:
                    trace_hook.active_cancel_signal = None
            else:
                # Worker thread is still finishing: keep session locked until it exits
                # so no concurrent turn writes to the same session files or trace log.
                runtime.invalidate(validated_id)
                handed_off_lock = True

                def _release_when_done(_task: asyncio.Task[None]) -> None:
                    runtime.invalidate(validated_id)
                    if lock.locked():
                        lock.release()

                producer.add_done_callback(_release_when_done)
    finally:
        if not handed_off_lock and lock.locked():
            lock.release()
