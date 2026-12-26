"""Screening works on standalone synthesis artifacts without a Researcher run."""

import json
from pathlib import Path

from typer.testing import CliRunner

from evals.__main__ import app
from evals.knowledge.claims import Article, grade_claims


def test_known_id_does_not_establish_support(tmp_path: Path) -> None:
    article = Article(
        body_md="The authors measured rainfall on Mars [PMID:40165544]. A precise dose is 3 sets [PMID:40165544].",
        allowed_ids=["PMID:40165544"],
        scope_only_ids=["PMID:40165544"],
        extracted_depth={"PMID:40165544": "abstract_only"},
    )
    path = tmp_path / "article.json"
    path.write_text(article.model_dump_json())
    result = CliRunner().invoke(app, ["knowledge", str(path)])
    assert result.exit_code == 0
    assert "Mars" not in result.output
    report = json.loads(result.output)
    assert (report["flagged"], report["attributed"]) == (1, 2)
    assert [c["verdict"] for c in report["claim_checks"]] == ["unreviewed", "unsupported_precision"]
    article.extracted_depth["PMID:40165544"] = "full_text"
    assert grade_claims(article)[1].verdict == "unreviewed"


def test_one_known_reference_cannot_hide_unknown_reference() -> None:
    article = Article(
        body_md="Claim [PMID:40165544] [PMID:99999999].",
        allowed_ids=["PMID:40165544"],
        extracted_depth={},
    )
    assert grade_claims(article)[0].flagged
    article.body_md = "No inline citations."
    assert grade_claims(article) == []
