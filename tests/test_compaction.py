"""Offline tests for TurnCompactingConversationManager and legacy session compatibility."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import cast

import pytest
from strands import Agent
from strands.agent.conversation_manager import SlidingWindowConversationManager
from strands.hooks.events import BeforeModelCallEvent
from strands.models.gemini import GeminiModel
from strands.session.file_session_manager import FileSessionManager
from strands.types.content import Message, Messages

from rehab_agent.agent import create_rehab_agent
from rehab_agent.compaction import COMPACTED_PREFIX, TurnCompactingConversationManager
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase


def _user_text(text: str) -> Message:
    return {"role": "user", "content": [{"text": text}]}


def _assistant_text(text: str) -> Message:
    return {"role": "assistant", "content": [{"text": text}]}


def _tool_exchange(
    tool_use_id: str,
    name: str,
    tool_input: dict[str, object],
    result_text: str,
    *,
    result_status: str = "success",
    reasoning_signature: str | None = None,
) -> list[Message]:
    tool_use: dict[str, object] = {"toolUseId": tool_use_id, "name": name, "input": tool_input}
    if reasoning_signature is not None:
        tool_use["reasoningSignature"] = reasoning_signature
    tr = {"toolUseId": tool_use_id, "status": result_status, "content": [{"text": result_text}]}
    return [
        cast(Message, {"role": "assistant", "content": [{"toolUse": tool_use}]}),
        cast(Message, {"role": "user", "content": [{"toolResult": tr}]}),
    ]


def _json_exchange(
    tool_use_id: str,
    name: str,
    tool_input: dict[str, object],
    payload: dict[str, object],
    *,
    result_status: str = "success",
    reasoning_signature: str | None = None,
) -> list[Message]:
    return _tool_exchange(
        tool_use_id,
        name,
        tool_input,
        json.dumps(payload),
        result_status=result_status,
        reasoning_signature=reasoning_signature,
    )


def _extract_tool_ids(messages: Messages) -> tuple[list[str], list[str]]:
    use_ids: list[str] = []
    result_ids: list[str] = []
    for msg in messages:
        for block in msg.get("content", []):
            if "toolUse" in block:
                use_ids.append(block["toolUse"]["toolUseId"])
            if "toolResult" in block:
                result_ids.append(block["toolResult"]["toolUseId"])
    return use_ids, result_ids


def _extract_plain_texts(messages: Messages) -> list[tuple[str, str]]:
    return [
        (msg["role"], block["text"])
        for msg in messages
        for block in msg.get("content", [])
        if "text" in block
    ]


def _serialized_size(messages: Messages) -> int:
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))


def _tool_text(msg: Message) -> str:
    first = msg["content"][0]["toolResult"]["content"][0]
    assert "text" in first
    return first["text"]


def _build_shoulder_impingement_history() -> Messages:
    """Build a realistic shoulder impingement intake + 7-card plan build history."""
    exchanges: list[list[Message]] = [
        [
            _user_text(
                "My orthopedist diagnosed right shoulder impingement (subacromial pain). "
                "No overhead pressing above 90 degrees for 4 weeks. I have bands and light dumbbells."
            )
        ],
        _json_exchange(
            "tu-local",
            "search_local_knowledge",
            {"query": "shoulder impingement subacromial", "scope": "all"},
            {
                "status": "ok",
                "query": "shoulder impingement subacromial",
                "scope": "all",
                "count": 6,
                "hits": [{"slug": f"s-{i}", "snippet": "Note " * 40} for i in range(6)],
            },
        ),
        _json_exchange(
            "tu-research",
            "research_topic",
            {"topic": "subacromial pain syndrome", "refresh_kb": True},
            {
                "status": "ok",
                "topic": "subacromial pain syndrome",
                "kb_slug": "shoulder-impingement",
                "evidence_tier": "high",
                "verified_sources": [{"pmid": f"3000000{i}"} for i in range(4)],
                "verified_videos": [{"video_id": f"vid0000000{i}"} for i in range(2)],
                "summary": "Clinical synthesis of progressive rotator cuff loading. " * 40,
            },
        ),
        _json_exchange(
            "tu-kb",
            "read_topic_kb",
            {"slug": "shoulder-impingement"},
            {
                "status": "ok",
                "kb": {"slug": "shoulder-impingement", "body_md": "## Mechanism\n" * 60},
            },
        ),
        _json_exchange(
            "tu-yt",
            "search_youtube",
            {"query": "shoulder external rotation exercise"},
            {
                "status": "ok",
                "query": "shoulder external rotation exercise",
                "count": 5,
                "videos": [
                    {"citation": f"YT:abc0000000{i}", "desc": "Cue " * 40} for i in range(5)
                ],
            },
        ),
        # Short tool result (<= 500 chars) should NOT be compacted.
        _json_exchange(
            "tu-short",
            "save_condition",
            {"diagnosis": "shoulder impingement", "body_area": "shoulder"},
            {"status": "saved", "condition": {"id": 1, "diagnosis": "impingement"}},
        ),
        # Error results (status="error" AND JSON {"status": "error"}) must stay verbatim.
        _tool_exchange(
            "tu-err-status",
            "search_youtube",
            {"query": "bad query"},
            "YouTube API quota exceeded while searching channels. " * 20,
            result_status="error",
        ),
        _json_exchange(
            "tu-err-json",
            "save_rehab_plan",
            {"condition_id": 1, "title": "Draft Plan"},
            {"status": "error", "error": "Unverified citation PMID:99999999 rejected. " * 20},
        ),
    ]

    # Seven save_exercise_card calls with oversized inputs (>700 chars) and outputs (>500 chars).
    for idx in range(1, 8):
        card_input: dict[str, object] = {
            "name": f"Shoulder Exercise {idx}",
            "slug": f"shoulder-exercise-{idx}",
            "body_area": "shoulder",
            "why_it_helps": "Builds posterior cuff and scapular upward rotation capacity. " * 10,
            "cues": [f"Coaching cue {c} keep ribs stacked and move slowly." for c in range(6)],
            "precautions": "Avoid sharp pinching above 90 degrees elevation. " * 5,
        }
        exchanges.append(
            _json_exchange(
                f"tu-card-{idx}",
                "save_exercise_card",
                card_input,
                {"status": "saved", "exercise": {**card_input, "revision": idx}},
                reasoning_signature="c2lnbmF0dXJl" if idx == 1 else None,
            )
        )

    plan_input: dict[str, object] = {
        "condition_id": 1,
        "title": "Right Shoulder Impingement — Phase 1 & 2",
        "understanding_md": "### Pillar 1\nSubacromial tendon irritation responds to load.\n" * 35,
        "action_plan_md": "### Pillar 2\nPerform exercises 3x/week keeping pain <= 3/10.\n" * 45,
        "cited_sources": ["PMID:30000000", "YT:abc00000001"],
    }
    exchanges.extend(
        [
            _json_exchange(
                "tu-ask",
                "save_rehab_plan",
                plan_input,
                {"status": "needs_clarification", "clarification_id": "token", "items": "x" * 600},
            ),
            _json_exchange(
                "tu-plan",
                "save_rehab_plan",
                plan_input,
                {
                    "status": "saved",
                    "plan": {
                        "id": 10,
                        "condition_id": 1,
                        "version": 1,
                        "title": plan_input["title"],
                        "verified_sources": [{"pmid": "30000000", "citation": "Study " * 45}],
                        "verified_videos": [{"video_id": "abc00000001", "title": "Demo " * 45}],
                    },
                },
            ),
            _json_exchange(
                "tu-overview",
                "get_patient_overview",
                {"include_resolved": False},
                {"status": "ok", "conditions": [{"id": 1, "notes": "x" * 600}]},
            ),
            _json_exchange(
                "tu-details",
                "get_condition_details",
                {"condition_id": 1},
                {
                    "status": "ok",
                    "condition": {"id": 1},
                    "latest_plan": {"version": 1, "md": "d " * 300},
                    "recent_checkins": [{"id": 1}, {"id": 2}],
                },
            ),
            _json_exchange(
                "tu-get-cards",
                "get_exercise_cards",
                {"slugs": ["shoulder-exercise-1", "shoulder-exercise-2"]},
                {
                    "status": "ok",
                    "count": 2,
                    "exercises": [{"slug": "shoulder-exercise-1", "why": "t " * 300}],
                    "missing": [],
                },
            ),
            [
                _assistant_text(
                    "I saved your right shoulder impingement condition, 7 tailored exercise cards, "
                    "and Phase 1 & 2 rehab plan respecting your 90-degree overhead precaution."
                )
            ],
        ]
    )
    return [msg for chunk in exchanges for msg in chunk]


def test_realistic_shoulder_session_compaction_reduction_pairing_and_stubs() -> None:
    messages = _build_shoulder_impingement_history()
    before_bytes = _serialized_size(messages)
    before_use_ids, before_result_ids = _extract_tool_ids(messages)
    before_texts = _extract_plain_texts(messages)

    manager = TurnCompactingConversationManager()
    assert manager.compact_messages(messages, include_final_turn=True) > 0
    reduction = 1.0 - (_serialized_size(messages) / before_bytes)
    assert reduction > 0.75, f"Expected >75% reduction, got {reduction:.1%}"

    after_use_ids, after_result_ids = _extract_tool_ids(messages)
    assert after_use_ids == before_use_ids == after_result_ids == before_result_ids
    assert _extract_plain_texts(messages) == before_texts

    uses_by_id: dict[str, dict[str, object]] = {}
    results_by_id: dict[str, str] = {}
    for msg in messages:
        for block in msg["content"]:
            if "toolUse" in block:
                tu = block["toolUse"]
                uses_by_id[tu["toolUseId"]] = cast(dict[str, object], tu)
            if "toolResult" in block:
                tr = block["toolResult"]
                first = tr["content"][0]
                assert "text" in first
                results_by_id[tr["toolUseId"]] = first["text"]

    assert results_by_id["tu-yt"] == (
        "[compacted] search_youtube(query=shoulder external rotation exercise): "
        "5 videos returned (cached in SQLite)."
    )
    assert results_by_id["tu-local"] == (
        "[compacted] search_local_knowledge(scope=all, query=shoulder impingement subacromial): "
        "6 hits returned."
    )
    assert results_by_id["tu-research"] == (
        "[compacted] research_topic(topic=subacromial pain syndrome): "
        "kb_slug=shoulder-impingement, tier=high, 4 sources, 2 videos."
    )
    assert results_by_id["tu-kb"] == (
        "[compacted] read_topic_kb(slug=shoulder-impingement): "
        "loaded Topic KB (call read_topic_kb again if needed)."
    )
    assert results_by_id["tu-card-1"] == (
        "[compacted] save_exercise_card: saved slug=shoulder-exercise-1 (rev 1)."
    )
    assert json.loads(results_by_id["tu-ask"])["clarification_id"] == "token"
    assert results_by_id["tu-plan"] == (
        "[compacted] save_rehab_plan: saved plan v1 for condition 1."
    )
    assert results_by_id["tu-details"].startswith(
        "[compacted] get_condition_details(condition_id=1): status=ok, plan=v1, 2 check-ins"
    )
    assert results_by_id["tu-get-cards"].startswith(
        "[compacted] get_exercise_cards: status=ok, 2 cards"
    )
    assert results_by_id["tu-overview"].startswith(
        "[compacted] get_patient_overview: status=ok, 1 conditions"
    )

    assert uses_by_id["tu-card-1"]["input"] == {
        "name": "Shoulder Exercise 1",
        "slug": "shoulder-exercise-1",
        "body_area": "shoulder",
        "_compacted": True,
    }
    assert uses_by_id["tu-card-1"]["reasoningSignature"] == "c2lnbmF0dXJl"
    assert uses_by_id["tu-plan"]["input"] == {
        "condition_id": 1,
        "title": "Right Shoulder Impingement — Phase 1 & 2",
        "_compacted": True,
    }

    assert not results_by_id["tu-short"].startswith(COMPACTED_PREFIX)
    assert "YouTube API quota exceeded" in results_by_id["tu-err-status"]
    assert not results_by_id["tu-err-status"].startswith(COMPACTED_PREFIX)
    assert "Unverified citation PMID:99999999" in results_by_id["tu-err-json"]
    assert not results_by_id["tu-err-json"].startswith(COMPACTED_PREFIX)

    gemini = GeminiModel(client_args={"api_key": "fake-key"}, model_id="gemini-test")
    assert len(gemini._format_request_content(messages)) == len(messages)


def test_active_turn_protection_and_keep_recent_completed_turns() -> None:
    def _yt_res(query: str, count: int) -> str:
        vids = [{"id": f"v{i}", "desc": "details " * 40} for i in range(count)]
        return json.dumps({"status": "ok", "query": query, "count": count, "videos": vids})

    turn1_result = _yt_res("rotator cuff", 3)
    turn2_result = _yt_res("scapular retraction", 2)
    messages: Messages = [
        _user_text("Turn 1 prompt"),
        *_tool_exchange("tu-1", "search_youtube", {"query": "rotator cuff"}, turn1_result),
        _assistant_text("Turn 1 reply"),
        _user_text("Turn 2 prompt"),
        *_tool_exchange("tu-2", "search_youtube", {"query": "scapular retraction"}, turn2_result),
    ]

    manager = TurnCompactingConversationManager()
    model = GeminiModel(client_args={"api_key": "fake"}, model_id="gemini-test")

    # BeforeModelCallEvent during active Turn 2 compacts Turn 1 ONLY.
    agent = Agent(model=model)
    agent.messages = copy.deepcopy(messages)
    manager._on_before_model_call_compact(BeforeModelCallEvent(agent=agent))
    assert _tool_text(agent.messages[2]).startswith(COMPACTED_PREFIX)
    assert _tool_text(agent.messages[6]) == turn2_result

    # apply_management while tool loop is still active also protects Turn 2.
    agent_mid = Agent(model=model)
    agent_mid.messages = copy.deepcopy(messages)
    manager.apply_management(agent_mid)
    assert _tool_text(agent_mid.messages[2]).startswith(COMPACTED_PREFIX)
    assert _tool_text(agent_mid.messages[6]) == turn2_result

    # keep_recent_completed_turns=1 preserves the most recent completed turn.
    completed_two = copy.deepcopy(messages) + [_assistant_text("Turn 2 final reply")]
    keep_one = TurnCompactingConversationManager(keep_recent_completed_turns=1)
    keep_one.compact_messages(completed_two, include_final_turn=True)
    assert _tool_text(completed_two[2]).startswith(COMPACTED_PREFIX)
    assert _tool_text(completed_two[6]) == turn2_result


def test_compaction_is_idempotent() -> None:
    messages = _build_shoulder_impingement_history()
    manager = TurnCompactingConversationManager()

    assert manager.compact_messages(messages, include_final_turn=True) > 0
    snapshot = copy.deepcopy(messages)
    assert manager.compact_messages(messages, include_final_turn=True) == 0
    assert messages == snapshot


def test_state_roundtrip_legacy_compatibility_and_validation() -> None:
    manager = TurnCompactingConversationManager()
    manager.removed_message_count = 6
    manager._model_call_count = 4
    state = manager.get_state()
    assert state == {
        "__name__": "TurnCompactingConversationManager",
        "removed_message_count": 6,
        "model_call_count": 4,
    }

    restored = TurnCompactingConversationManager()
    assert restored.restore_from_session(state) is None
    assert restored.removed_message_count == 6
    assert restored._model_call_count == 4

    legacy_state: dict[str, object] = {
        "__name__": "SlidingWindowConversationManager",
        "removed_message_count": 12,
        "model_call_count": 7,
    }
    legacy_copy = dict(legacy_state)
    from_legacy = TurnCompactingConversationManager()
    assert from_legacy.restore_from_session(legacy_state) is None
    assert legacy_state == legacy_copy
    assert from_legacy.removed_message_count == 12
    assert from_legacy._model_call_count == 7
    assert from_legacy.get_state()["__name__"] == "TurnCompactingConversationManager"

    with pytest.raises(ValueError, match="Invalid conversation manager state"):
        TurnCompactingConversationManager().restore_from_session(
            {"__name__": "SummarizingConversationManager", "removed_message_count": 0}
        )

    with pytest.raises(ValueError):
        TurnCompactingConversationManager(min_result_chars=-1)
    with pytest.raises(ValueError):
        TurnCompactingConversationManager(min_input_chars=-1)
    with pytest.raises(ValueError):
        TurnCompactingConversationManager(keep_recent_completed_turns=-1)


def test_create_rehab_agent_wires_manager_and_resumes_legacy_file_session(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="fake-test-key",
        gemini_model_id="gemini-3.8-flash",
        data_dir=tmp_path / "data",
    )
    settings.ensure_dirs()
    db = RehabDatabase(settings.db_path)

    legacy_session = FileSessionManager(
        session_id="legacy-shoulder",
        storage_dir=str(settings.sessions_dir),
    )
    legacy_messages = _build_shoulder_impingement_history()
    legacy_agent = Agent(
        model=GeminiModel(client_args={"api_key": "fake-test-key"}, model_id="gemini-3.8-flash"),
        session_manager=legacy_session,
        conversation_manager=SlidingWindowConversationManager(),
        agent_id="rehab_agent",
        messages=copy.deepcopy(legacy_messages),
    )
    assert legacy_agent.conversation_manager.get_state()["__name__"] == (
        "SlidingWindowConversationManager"
    )

    agent_json = (
        settings.sessions_dir
        / "session_legacy-shoulder"
        / "agents"
        / "agent_rehab_agent"
        / "agent.json"
    )
    persisted = json.loads(agent_json.read_text(encoding="utf-8"))
    assert persisted["conversation_manager_state"]["__name__"] == "SlidingWindowConversationManager"

    resumed_agent, _ = create_rehab_agent(
        settings=settings,
        db=db,
        session_id="legacy-shoulder",
        show_traces_in_cli=False,
    )
    assert isinstance(resumed_agent.conversation_manager, TurnCompactingConversationManager)
    assert len(resumed_agent.messages) == len(legacy_messages)

    before_bytes = _serialized_size(resumed_agent.messages)
    resumed_agent.messages.append(_user_text("How should I progress Phase 2 next week?"))
    resumed_agent.hooks.invoke_callbacks(BeforeModelCallEvent(agent=resumed_agent))
    after_bytes = _serialized_size(resumed_agent.messages)

    assert after_bytes < before_bytes * 0.30
    assert resumed_agent.messages[-1]["content"][0]["text"] == (
        "How should I progress Phase 2 next week?"
    )
