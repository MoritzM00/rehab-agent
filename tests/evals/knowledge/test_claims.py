"""Screening works on standalone synthesis artifacts without a Researcher run."""

import json
from pathlib import Path

from typer.testing import CliRunner

from evals.__main__ import app
from evals.knowledge.claims import Article, ClaimRule, grade_claims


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
    assert all(c["verdict"] == "unreviewed" for c in report["claim_checks"])
    assert [c["flags"] for c in report["claim_checks"]] == [[], ["precision_requires_review"]]
    article.extracted_depth["PMID:40165544"] = "full_text"
    assert not grade_claims(article)[1].flagged


def test_one_known_reference_cannot_hide_unknown_reference() -> None:
    article = Article(
        body_md="Claim [PMID:40165544] [PMID:99999999].",
        allowed_ids=["PMID:40165544"],
        extracted_depth={},
    )
    assert grade_claims(article)[0].flagged
    article.body_md = "No inline citations."
    assert grade_claims(article) == []


def test_source_and_phrase_matches_are_only_review_signals() -> None:
    source = "PMID:37169370"
    article = Article(
        body_md=(
            "The review does not establish a universal shoulder schedule [PMID:37169370]. "
            "This paper was included [PMID:37169370]."
        ),
        allowed_ids=[source],
        extracted_depth={source: "abstract_only"},
        rules=[
            ClaimRule(
                claim_id="schedule",
                description="Exact training schedule",
                supporting_ids=[source],
                required_depth="full_text",
                contradiction_phrases=["universal shoulder schedule"],
            )
        ],
    )
    negation, unrelated = grade_claims(article)
    assert negation.flags == ["contradiction_phrase_detected", "depth_requirement_unmet"]
    assert unrelated.flags == ["depth_requirement_unmet"]
    assert negation.verdict == unrelated.verdict == "unreviewed"
