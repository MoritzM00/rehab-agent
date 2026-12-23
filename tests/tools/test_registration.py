"""Coach tool registration and trace hook wiring."""

from pathlib import Path

from rehab_agent.agent import create_rehab_agent
from rehab_agent.config import Settings
from rehab_agent.storage.db import RehabDatabase


def test_create_rehab_agent_wires_tools_and_hooks(tmp_path: Path) -> None:
    settings = Settings(
        gemini_api_key="fake-test-key",
        gemini_model_id="gemini-3.8-flash",
        data_dir=tmp_path / "data",
    )
    db = RehabDatabase(settings.db_path)

    agent, trace_hook = create_rehab_agent(
        settings=settings,
        db=db,
        session_id="wiring-check",
        show_traces_in_cli=False,
    )

    assert agent is not None
    assert trace_hook.session_id == "wiring-check"
    registered_tools = set(agent.tool_names)
    assert registered_tools == {
        "get_patient_overview",
        "get_condition_details",
        "compare_plan_versions",
        "save_condition",
        "save_rehab_plan",
        "preview_weekly_schedule",
        "log_checkin",
        "search_local_knowledge",
        "list_topic_kbs",
        "read_topic_kb",
        "list_exercise_cards",
        "get_exercise_cards",
        "save_exercise_card",
        "link_exercise_alternative",
        "review_exercise_alternatives",
        "prepare_exercise_cards",
        "search_youtube",
        "research_topic",
    }
