"""Upgrade a populated v12 database and exercise clinical deletion."""

import sqlite3
from pathlib import Path

from rehab_agent.storage.db import RehabDatabase


def test_clarification_migration(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    db = RehabDatabase(path)
    condition = db.upsert_condition(diagnosis="Fixture", body_area="test")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TRIGGER clear_plan_clarification")
        conn.execute("DROP TABLE plan_clarifications")
        conn.execute("PRAGMA user_version=12")
    reopened = RehabDatabase(path)
    assert reopened.get_condition(condition["id"]) == condition
    with reopened._connect() as conn:
        conn.execute(
            "INSERT INTO plan_clarifications VALUES (?, 'token', '{}')", (condition["id"],)
        )
        conn.execute("PRAGMA user_version=12")
    with RehabDatabase(path)._connect() as conn:
        assert conn.execute("SELECT token FROM plan_clarifications").fetchone()[0] == "token"
        conn.execute("DELETE FROM conditions")
        assert conn.execute("SELECT COUNT(*) FROM plan_clarifications").fetchone()[0] == 0
