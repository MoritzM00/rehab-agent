"""Turn-boundary conversation context compaction for Strands Agents."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, cast

from strands.agent.conversation_manager import SlidingWindowConversationManager
from strands.hooks.events import BeforeModelCallEvent
from strands.hooks.registry import HookRegistry
from strands.types.content import ContentBlock, Message, Messages
from strands.types.tools import ToolResult, ToolResultContent, ToolUse

from rehab_agent.tracing import extract_tool_json_error

if TYPE_CHECKING:
    from strands import Agent

logger = logging.getLogger(__name__)

COMPACTED_PREFIX = "[compacted] "
DEFAULT_MIN_RESULT_CHARS = 500
DEFAULT_MIN_INPUT_CHARS = 700
_LEGACY_MANAGER_NAMES = frozenset({"SlidingWindowConversationManager"})
_TOOL_INPUT_KEEP_KEYS: dict[str, tuple[str, ...]] = {
    "save_exercise_card": ("name", "slug", "body_area"),
    "save_rehab_plan": ("condition_id", "title"),
    "save_topic_kb": ("topic", "slug"),
    "save_condition": ("condition_id", "diagnosis", "body_area"),
}
_GENERIC_INPUT_KEEP_KEYS = (
    "condition_id",
    "slug",
    "topic",
    "query",
    "scope",
    "title",
    "name",
    "body_area",
)
_GENERIC_COUNT_KEYS = ("exercises", "topics", "conditions", "hits", "videos", "items")


def _clip(value: object, max_chars: int = 80) -> str:
    """Collapse whitespace and clip a value to a concise single-line string."""
    text = " ".join(str(value).split())
    return text if len(text) <= max_chars else text[: max_chars - 3].rstrip() + "..."


def _safe_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_json_object(text: str) -> dict[str, object] | None:
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return cast(dict[str, object], parsed) if isinstance(parsed, dict) else None


def _nested_mapping(
    payload: Mapping[str, object] | None,
    key: str,
) -> Mapping[str, object] | None:
    if payload is None:
        return None
    value = payload.get(key)
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else None


def _nested_list_len(payload: Mapping[str, object] | None, key: str) -> int | None:
    if payload is None:
        return None
    value = payload.get(key)
    return len(value) if isinstance(value, list) else None


def _is_plain_role_message(
    message: Mapping[str, object],
    *,
    role: str,
    forbidden_block_key: str,
) -> bool:
    if message.get("role") != role:
        return False
    content = message.get("content")
    if not isinstance(content, list):
        return False
    has_text = False
    for block in content:
        if not isinstance(block, Mapping):
            continue
        if forbidden_block_key in block:
            return False
        if "text" in block:
            has_text = True
    return has_text


def _is_plain_user_message(message: Mapping[str, object]) -> bool:
    """Return True for a user prompt message (has text, no toolResult)."""
    return _is_plain_role_message(message, role="user", forbidden_block_key="toolResult")


def _is_plain_assistant_message(message: Mapping[str, object]) -> bool:
    """Return True for a final assistant text reply (has text, no toolUse)."""
    return _is_plain_role_message(message, role="assistant", forbidden_block_key="toolUse")


def _compute_compact_before_idx(
    messages: Sequence[Mapping[str, object]],
    *,
    include_final_turn: bool,
    keep_recent_completed_turns: int,
) -> int:
    """Determine the exclusive upper-bound index of messages eligible for compaction."""
    if not messages:
        return 0
    plain_user_indices = [idx for idx, msg in enumerate(messages) if _is_plain_user_message(msg)]
    if include_final_turn and _is_plain_assistant_message(messages[-1]):
        if keep_recent_completed_turns == 0:
            return len(messages) - 1
        boundary_pos = len(plain_user_indices) - keep_recent_completed_turns
        return plain_user_indices[boundary_pos] if boundary_pos >= 0 else 0

    if not plain_user_indices:
        return 0
    boundary_pos = len(plain_user_indices) - 1 - keep_recent_completed_turns
    return plain_user_indices[boundary_pos] if boundary_pos >= 0 else 0


def _compact_tool_input(
    tool_name: str,
    tool_input: Mapping[str, object],
    *,
    min_input_chars: int,
) -> dict[str, object] | None:
    """Return a compacted replacement dict for an oversized toolUse.input, or None to keep."""
    if tool_input.get("_compacted") is True:
        return None
    serialized = json.dumps(tool_input, ensure_ascii=False, default=str)
    if len(serialized) <= min_input_chars:
        return None

    compacted: dict[str, object] = {}
    specific_keys = _TOOL_INPUT_KEEP_KEYS.get(tool_name)
    if specific_keys is not None:
        for key in specific_keys:
            if key in tool_input and tool_input[key] is not None:
                compacted[key] = tool_input[key]
    else:
        for key in _GENERIC_INPUT_KEEP_KEYS:
            val = tool_input.get(key)
            if isinstance(val, (str, int, float, bool)) and len(str(val)) <= 160:
                compacted[key] = val
        compacted["_original_chars"] = len(serialized)

    compacted["_compacted"] = True
    compacted_serialized = json.dumps(compacted, ensure_ascii=False, default=str)
    return compacted if len(compacted_serialized) < len(serialized) else None


def _is_error_tool_result(tool_result: Mapping[str, object]) -> bool:
    """Return True if a toolResult represents an error and must be preserved in full."""
    if str(tool_result.get("status", "")).lower() == "error":
        return True
    items = tool_result.get("content")
    if not isinstance(items, list):
        return False
    for item in items:
        if isinstance(item, Mapping):
            text = item.get("text")
            if isinstance(text, str) and extract_tool_json_error(text) is not None:
                return True
    return False


def _format_tool_result_stub(
    tool_name: str,
    tool_input: Mapping[str, object],
    result_text: str,
) -> str:
    """Build a concise, deterministic 1-line stub summarizing a compacted tool result."""
    payload = _parse_json_object(result_text)
    orig_chars = len(result_text)

    if tool_name == "search_youtube":
        query = (payload.get("query") if payload else None) or tool_input.get("query") or ""
        count = _safe_int(payload.get("count")) if payload else None
        if count is None:
            count = _nested_list_len(payload, "videos")
        return (
            f"{COMPACTED_PREFIX}search_youtube(query={_clip(query)}): "
            f"{count if count is not None else 0} videos returned (cached in SQLite)."
        )

    if tool_name == "search_local_knowledge":
        scope = (payload.get("scope") if payload else None) or tool_input.get("scope") or "all"
        query = (payload.get("query") if payload else None) or tool_input.get("query") or ""
        count = _safe_int(payload.get("count")) if payload else None
        if count is None:
            count = _nested_list_len(payload, "hits")
        return (
            f"{COMPACTED_PREFIX}search_local_knowledge("
            f"scope={_clip(scope)}, query={_clip(query)}): "
            f"{count if count is not None else 0} hits returned."
        )

    if tool_name == "research_topic":
        topic = (payload.get("topic") if payload else None) or tool_input.get("topic") or ""
        kb_slug = (payload.get("kb_slug") if payload else None) or "none"
        tier = (payload.get("evidence_tier") if payload else None) or "unknown"
        sources = _nested_list_len(payload, "verified_sources") or 0
        videos = _nested_list_len(payload, "verified_videos") or 0
        return (
            f"{COMPACTED_PREFIX}research_topic(topic={_clip(topic)}): "
            f"kb_slug={_clip(kb_slug)}, tier={_clip(tier)}, {sources} sources, {videos} videos."
        )

    if tool_name == "read_topic_kb":
        kb_obj = _nested_mapping(payload, "kb")
        slug = (kb_obj.get("slug") if kb_obj else None) or tool_input.get("slug") or "unknown"
        return (
            f"{COMPACTED_PREFIX}read_topic_kb(slug={_clip(slug)}): "
            "loaded Topic KB (call read_topic_kb again if needed)."
        )

    if tool_name == "save_exercise_card":
        ex_obj = _nested_mapping(payload, "exercise")
        slug = (
            (ex_obj.get("slug") if ex_obj else None)
            or tool_input.get("slug")
            or tool_input.get("name")
            or "unknown"
        )
        rev = ex_obj.get("revision") if ex_obj else None
        rev_label = rev if _safe_int(rev) is not None else "?"
        return f"{COMPACTED_PREFIX}save_exercise_card: saved slug={_clip(slug)} (rev {rev_label})."

    if tool_name == "save_rehab_plan":
        if payload and payload.get("status") == "needs_clarification":
            return result_text
        plan_obj = _nested_mapping(payload, "plan")
        version = plan_obj.get("version") if plan_obj else None
        version_label = version if _safe_int(version) is not None else "?"
        condition_id = (
            (plan_obj.get("condition_id") if plan_obj else None)
            or tool_input.get("condition_id")
            or "?"
        )
        return (
            f"{COMPACTED_PREFIX}save_rehab_plan: "
            f"saved plan v{version_label} for condition {condition_id}."
        )

    if tool_name == "get_condition_details":
        cond_obj = _nested_mapping(payload, "condition")
        cid = (cond_obj.get("id") if cond_obj else None) or tool_input.get("condition_id") or "?"
        latest_plan = _nested_mapping(payload, "latest_plan")
        plan_ver = latest_plan.get("version") if latest_plan else None
        plan_label = f"v{plan_ver}" if _safe_int(plan_ver) is not None else "none"
        checkins = _nested_list_len(payload, "recent_checkins") or 0
        status = (payload.get("status") if payload else None) or "ok"
        return (
            f"{COMPACTED_PREFIX}get_condition_details(condition_id={cid}): "
            f"status={_clip(status)}, plan={plan_label}, {checkins} check-ins ({orig_chars} chars)."
        )

    if tool_name == "get_exercise_cards":
        status = (payload.get("status") if payload else None) or "ok"
        count = _safe_int(payload.get("count")) if payload else None
        if count is None:
            count = _nested_list_len(payload, "exercises")
        return (
            f"{COMPACTED_PREFIX}get_exercise_cards: "
            f"status={_clip(status)}, {count if count is not None else 0} cards ({orig_chars} chars)."
        )

    if tool_name == "get_patient_overview":
        status = (payload.get("status") if payload else None) or "ok"
        count = _nested_list_len(payload, "conditions") or 0
        return (
            f"{COMPACTED_PREFIX}get_patient_overview: "
            f"status={_clip(status)}, {count} conditions ({orig_chars} chars)."
        )

    label = _clip(tool_name) if tool_name else "tool"
    if payload is not None:
        status = _clip(payload.get("status") or "ok")
        count = _safe_int(payload.get("count"))
        if count is None:
            for key in _GENERIC_COUNT_KEYS:
                count = _nested_list_len(payload, key)
                if count is not None:
                    break
        if count is not None:
            return (
                f"{COMPACTED_PREFIX}{label}: status={status}, {count} items ({orig_chars} chars)."
            )
        return f"{COMPACTED_PREFIX}{label}: status={status} ({orig_chars} chars)."
    return f"{COMPACTED_PREFIX}{label}: {orig_chars} chars."


def _build_tool_use_lookup(
    messages: Sequence[Message],
) -> dict[str, tuple[str, dict[str, object]]]:
    """Map toolUseId -> (tool_name, original_input_copy) across the given messages."""
    lookup: dict[str, tuple[str, dict[str, object]]] = {}
    for msg in messages:
        for block in msg.get("content", []):
            if "toolUse" not in block:
                continue
            tool_use = block["toolUse"]
            tool_use_id = str(tool_use.get("toolUseId") or "")
            if not tool_use_id:
                continue
            tool_name = str(tool_use.get("name") or "")
            raw_input = tool_use.get("input")
            copied_input = (
                dict(cast(Mapping[str, object], raw_input))
                if isinstance(raw_input, Mapping)
                else {}
            )
            lookup[tool_use_id] = (tool_name, copied_input)
    return lookup


class TurnCompactingConversationManager(SlidingWindowConversationManager):
    """SlidingWindowConversationManager that compacts ephemeral tool payloads across completed turns."""

    def __init__(
        self,
        window_size: int = 40,
        should_truncate_results: bool = True,
        *,
        per_turn: bool | int = False,
        pin_first: int | None = None,
        min_result_chars: int = DEFAULT_MIN_RESULT_CHARS,
        min_input_chars: int = DEFAULT_MIN_INPUT_CHARS,
        keep_recent_completed_turns: int = 0,
    ) -> None:
        if min_result_chars < 0:
            raise ValueError(f"min_result_chars must be non-negative, got {min_result_chars}")
        if min_input_chars < 0:
            raise ValueError(f"min_input_chars must be non-negative, got {min_input_chars}")
        if keep_recent_completed_turns < 0:
            raise ValueError(
                f"keep_recent_completed_turns must be non-negative, got {keep_recent_completed_turns}"
            )
        super().__init__(
            window_size=window_size,
            should_truncate_results=should_truncate_results,
            per_turn=per_turn,
            pin_first=pin_first,
        )
        self.min_result_chars = min_result_chars
        self.min_input_chars = min_input_chars
        self.keep_recent_completed_turns = keep_recent_completed_turns

    def register_hooks(self, registry: HookRegistry, **kwargs: object) -> None:
        """Register superclass hooks plus prior-turn compaction before model calls."""
        super().register_hooks(registry, **kwargs)
        registry.add_callback(BeforeModelCallEvent, self._on_before_model_call_compact)

    def _on_before_model_call_compact(self, event: BeforeModelCallEvent) -> None:
        """Compact completed prior turns before sending messages to the model."""
        compacted = self.compact_messages(event.agent.messages, include_final_turn=False)
        if compacted > 0:
            logger.debug(
                "compacted_blocks=<%d> | compacted prior turns before model call", compacted
            )

    def restore_from_session(self, state: Mapping[str, object]) -> list[Message] | None:
        """Restore manager state, accepting both current and legacy SlidingWindowConversationManager states."""
        manager_name = state.get("__name__")
        if manager_name != self.__class__.__name__ and manager_name not in _LEGACY_MANAGER_NAMES:
            raise ValueError("Invalid conversation manager state.")

        normalized_state: dict[str, object] = {**state, "__name__": self.__class__.__name__}
        return super().restore_from_session(normalized_state)

    def apply_management(self, agent: Agent, **kwargs: object) -> None:
        """Compact completed turns, then apply sliding window management."""
        compacted = self.compact_messages(agent.messages, include_final_turn=True)
        if compacted > 0:
            logger.debug(
                "compacted_blocks=<%d> | compacted completed turns after invocation", compacted
            )
        super().apply_management(agent, **kwargs)

    def _compact_tool_result(
        self,
        tool_result: ToolResult,
        tool_use_lookup: Mapping[str, tuple[str, dict[str, object]]],
    ) -> tuple[ToolResult, int]:
        if _is_error_tool_result(cast(Mapping[str, object], tool_result)):
            return tool_result, 0
        tool_use_id = str(tool_result.get("toolUseId") or "")
        tool_name, tool_input = tool_use_lookup.get(tool_use_id, ("", {}))
        new_items: list[ToolResultContent] = []
        compacted = 0
        for item in tool_result.get("content", []):
            if "text" in item:
                text = item["text"]
                if (
                    isinstance(text, str)
                    and not text.startswith(COMPACTED_PREFIX)
                    and len(text) > self.min_result_chars
                ):
                    stub = _format_tool_result_stub(tool_name, tool_input, text)
                    if len(stub) < len(text):
                        new_items.append({"text": stub})
                        compacted += 1
                        continue
            new_items.append(item)
        if compacted == 0:
            return tool_result, 0
        return {**tool_result, "content": new_items}, compacted

    def compact_messages(self, messages: Messages, *, include_final_turn: bool) -> int:
        """Compact oversized toolUse inputs and non-error toolResult texts before the turn boundary.

        Returns the number of tool blocks compacted. Never drops or orphans toolUse/toolResult pairs.
        """
        compact_before_idx = _compute_compact_before_idx(
            messages,
            include_final_turn=include_final_turn,
            keep_recent_completed_turns=self.keep_recent_completed_turns,
        )
        if compact_before_idx <= 0:
            return 0

        tool_use_lookup = _build_tool_use_lookup(messages[:compact_before_idx])
        compacted_count = 0

        for idx in range(compact_before_idx):
            message = messages[idx]
            new_blocks: list[ContentBlock] = []
            message_changed = False

            for block in message.get("content", []):
                if "toolUse" in block:
                    tool_use = block["toolUse"]
                    raw_input = tool_use.get("input")
                    if isinstance(raw_input, Mapping):
                        compacted_input = _compact_tool_input(
                            str(tool_use.get("name") or ""),
                            cast(Mapping[str, object], raw_input),
                            min_input_chars=self.min_input_chars,
                        )
                        if compacted_input is not None:
                            updated_tu = cast(ToolUse, {**tool_use, "input": compacted_input})
                            new_blocks.append({"toolUse": updated_tu})
                            message_changed = True
                            compacted_count += 1
                            continue
                    new_blocks.append(block)
                    continue

                if "toolResult" in block:
                    updated_tr, delta = self._compact_tool_result(
                        block["toolResult"], tool_use_lookup
                    )
                    if delta > 0:
                        new_blocks.append({"toolResult": updated_tr})
                        message_changed = True
                        compacted_count += delta
                    else:
                        new_blocks.append(block)
                    continue

                new_blocks.append(block)

            if message_changed:
                message["content"] = new_blocks

        return compacted_count
