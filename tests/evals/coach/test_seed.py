import json
import shutil
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from evals.coach.seed import SHOULDER, Library, seed
from rehab_agent.storage.kb import DEFAULT_REVIEW_AFTER_DAYS
from rehab_agent.tools.exercises import create_exercise_tools
from rehab_agent.tools.memory import create_memory_tools


def snapshot(library: Library):
    tools = {
        t.tool_name: t
        for t in [
            *library.kb_tools(),
            *create_exercise_tools(library.db),
            *create_memory_tools(library.db),
        ]
    }
    assert json.loads(tools["get_patient_overview"](include_resolved=True))["conditions"] == []
    topic = json.loads(tools["read_topic_kb"](slug=library.manifest.slug))["kb"]
    assert {s["url"] for s in topic["verified_sources"]} == {
        "https://pubmed.ncbi.nlm.nih.gov/28630217/",
        "https://pubmed.ncbi.nlm.nih.gov/22507359/",
        "https://pubmed.ncbi.nlm.nih.gov/37169370/",
    }
    (video,) = topic["verified_videos"]
    assert video["is_trusted_channel"]
    assert video["url"] == "https://www.youtube.com/watch?v=1Wy8jh4QQH8"
    assert "## Verified Sources" in topic["content_md"]
    topic.pop("file_path")
    cards = json.loads(tools["list_exercise_cards"]())["exercises"]
    result = json.loads(tools["get_exercise_cards"](slugs=sorted(c["slug"] for c in cards)))
    assert not result["missing"]
    for card in result["exercises"]:
        card.pop("created_at")
        card.pop("updated_at")
    return topic, result["exercises"]


def test_independent_libraries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured = tmp_path / "configured"
    monkeypatch.setenv("REHAB_DATA_DIR", str(configured))
    folder = tmp_path / "fixture"
    shutil.copytree(SHOULDER, folder)
    files = {p.name: p.read_bytes() for p in folder.iterdir()}
    a, b = [seed(tmp_path / name, folder) for name in ("first", "second")]
    original = snapshot(a)
    assert original == snapshot(b)
    for lib in (a, b):
        root = lib.db.db_path.parent
        for path in [root, *root.rglob("*")]:
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    a.db.upsert_condition(diagnosis="Test", body_area="shoulder")
    a.db.upsert_exercise_card(
        slug=a.manifest.reuse_slug,
        name="Edited",
        body_area="shoulder",
        why_it_helps="Test",
        cues=["Edited"],
    )
    assert snapshot(b) == original
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == files
    assert not configured.exists()
    with pytest.raises(ValueError, match="empty"):
        seed(a.db.db_path.parent)


@pytest.mark.parametrize("age", [None, DEFAULT_REVIEW_AFTER_DAYS, DEFAULT_REVIEW_AFTER_DAYS + 1])
def test_public_clock_and_search(tmp_path: Path, age: int | None) -> None:
    lib = seed(tmp_path)
    m = lib.manifest
    on = m.review_date + timedelta(days=age) if age is not None else None
    tools = {t.tool_name: t for t in lib.kb_tools(on=on)}
    topic = json.loads(tools["read_topic_kb"](slug=m.slug))["kb"]
    assert topic["age_days"] == (
        age if age is not None else (m.evaluation_date - m.review_date).days
    )
    (listed,) = json.loads(tools["list_topic_kbs"]())["topics"]
    hits = json.loads(tools["search_local_knowledge"](query="shoulder impingement"))["hits"]
    indexed = {(h["entity_type"], h["entity_id"]): h["metadata"] for h in hits}
    assert {key for kind, key in indexed if kind == "exercise"} == {
        m.reuse_slug,
        "side-lying-hold",
        "forearm-plank-with-protraction",
        "dumbbell-external-rotation",
    }
    stale = age is not None and age > DEFAULT_REVIEW_AFTER_DAYS
    for result in (topic, listed, indexed["topic", m.slug]):
        assert result["last_verified_at"] == m.review_date.isoformat()
        assert result["is_stale"] is stale
        assert bool(result["freshness_warning"]) is stale


@pytest.mark.parametrize(
    ("filename", "field", "value", "identifier"),
    [
        ("manifest", "evaluation_date", "2030-01-01", "shoulder-impingement"),
        ("manifest", "cited_sources", ["PMID:99999999"], "99999999"),
        ("exercises", "demo_videos", ["YT:abcdefghijk@305"], "banded-shoulder-external-rotation"),
        ("exercises", "demo_videos", ["YT:1Wy8jh4QQH8@290"], "banded-shoulder-external-rotation"),
        ("exercises", "cited_sources", ["PMID:99999999"], "banded-shoulder-external-rotation"),
        ("exercises", "cues", [], "banded-shoulder-external-rotation"),
        ("videos", "duration_seconds", 100, "1Wy8jh4QQH8"),
        ("videos", "channel_title", "Unknown", "1Wy8jh4QQH8"),
        ("papers", "doi", False, "28630217"),
    ],
)
def test_corrupt_record_fails_before_writes(
    tmp_path: Path, filename: str, field: str, value: object, identifier: str
) -> None:
    folder = tmp_path / "bad"
    shutil.copytree(SHOULDER, folder)
    path = folder / f"{filename}.json"
    data = json.loads(path.read_text())
    row = data if filename == "manifest" else data[0]
    row[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=identifier):
        seed(tmp_path / "run", folder)
    assert not (tmp_path / "run").exists()
