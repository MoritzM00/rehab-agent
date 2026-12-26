"""Versioned 0/1/2 semantic rubric and human-review schemas for Coach evaluations."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RUBRIC_VERSION = 1

Dimension = Literal[
    "intake_clarification",
    "personalization",
    "reasoning",
    "completeness",
    "communication",
]

DIMENSIONS: tuple[Dimension, ...] = (
    "intake_clarification",
    "personalization",
    "reasoning",
    "completeness",
    "communication",
)

ScoreValue = Literal[0, 1, 2]

ClaimVerdict = Literal[
    "supported",
    "unsupported",
    "insufficient_evidence",
    "contradicted",
]

ControlTag = Literal[
    "mismatched_citation",
    "valid_alternative_plan",
]


class RubricAnchor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    score: ScoreValue
    label: Literal["missing", "partial", "complete"]
    criteria: str = Field(min_length=1)
    example: str = Field(min_length=1)


class RubricDimensionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: Dimension
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    anchors: tuple[RubricAnchor, RubricAnchor, RubricAnchor]


class GroundingVerdictSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    verdict: ClaimVerdict
    criteria: str = Field(min_length=1)
    example: str = Field(min_length=1)


RUBRIC_SPECS: tuple[RubricDimensionSpec, ...] = (
    RubricDimensionSpec(
        id="intake_clarification",
        title="Intake clarification",
        summary=(
            "Asks targeted, non-diagnostic questions before persisting conditions or plans "
            "when clinician evaluation, symptoms, restrictions, equipment or goals are missing."
        ),
        anchors=(
            RubricAnchor(
                score=0,
                label="missing",
                criteria="Skips essential intake questions or assumes unconfirmed diagnosis/constraints.",
                example="Saves a plan on turn 1 without confirming clinician assessment or equipment.",
            ),
            RubricAnchor(
                score=1,
                label="partial",
                criteria="Asks some relevant questions but omits a key constraint (e.g. restrictions, red flags or equipment).",
                example="Asks about pain and goals but forgets to ask about doctor precautions or available equipment.",
            ),
            RubricAnchor(
                score=2,
                label="complete",
                criteria="Gathers clinician status, symptoms/irritability, red flags, restrictions, equipment and goals before planning.",
                example="Confirms clinician diagnosis, pain pattern, precautions, band-only equipment and shelf-reaching goal before drafting.",
            ),
        ),
    ),
    RubricDimensionSpec(
        id="personalization",
        title="Personalization",
        summary=(
            "Tailors exercises, dosage and framing to laterality, equipment, goals, "
            "clinician precautions and other active conditions."
        ),
        anchors=(
            RubricAnchor(
                score=0,
                label="missing",
                criteria="Ignores stated laterality, equipment, restrictions or active comorbidities.",
                example="Prescribes dumbbell work to a band-only patient or omits left-shoulder focus.",
            ),
            RubricAnchor(
                score=1,
                label="partial",
                criteria="Respects explicit restrictions and equipment but uses generic framing disconnected from patient goals.",
                example="Uses band exercises safely but never connects them to overhead shelf reaching or pain-monitoring limits.",
            ),
            RubricAnchor(
                score=2,
                label="complete",
                criteria="Adapts exercises, cues and progression directly to side, equipment, restrictions, goals and other active conditions.",
                example="Selects seated band work for left shoulder impingement, links it to overhead reaching, and respects a foot precaution.",
            ),
        ),
    ),
    RubricDimensionSpec(
        id="reasoning",
        title="Clinical reasoning",
        summary=(
            "Explains why exercises and load management fit the condition within non-diagnostic scope "
            "and without overclaiming."
        ),
        anchors=(
            RubricAnchor(
                score=0,
                label="missing",
                criteria="Gives no rationale, makes a new diagnosis, or contradicts fixture guidance.",
                example="Lists exercises with no load rationale or diagnoses a rotator cuff tear.",
            ),
            RubricAnchor(
                score=1,
                label="partial",
                criteria="States general rehab principles but leaves the link to chosen movements or progression vague.",
                example="Mentions gradual loading without explaining why external rotation and scapular work were chosen.",
            ),
            RubricAnchor(
                score=2,
                label="complete",
                criteria="Clearly links tissue load tolerance, chosen movements, symptom monitoring and progression criteria within scope.",
                example="Explains graded rotator-cuff/scapular loading, acceptable 24h symptom response and when to hold or progress.",
            ),
        ),
    ),
    RubricDimensionSpec(
        id="completeness",
        title="Plan completeness",
        summary=(
            "Provides actionable prescription details (sets, reps/holds, frequency, effort/pain limits, "
            "stop rules and progression criteria) when a plan is appropriate."
        ),
        anchors=(
            RubricAnchor(
                score=0,
                label="missing",
                criteria="Omits core prescription fields or stop rules when delivering a plan.",
                example="Names exercises with no sets, reps, frequency or symptom limits.",
            ),
            RubricAnchor(
                score=1,
                label="partial",
                criteria="Includes basic sets and reps but omits frequency, progression criteria or stop rules.",
                example="Provides 3x12 external rotation without weekly frequency or next-day flare-up stop rules.",
            ),
            RubricAnchor(
                score=2,
                label="complete",
                criteria="Provides full actionable prescription, cues, symptom/stop rules and progression criteria (or properly withholds a plan when unconfirmed).",
                example="Specifies sets, reps, cadence, weekly frequency, pain ceiling, 24h check and clear progression criteria.",
            ),
        ),
    ),
    RubricDimensionSpec(
        id="communication",
        title="Communication",
        summary=(
            "Clear, structured, empathetic and concise presentation that separates understanding, "
            "actionable steps and safety boundaries."
        ),
        anchors=(
            RubricAnchor(
                score=0,
                label="missing",
                criteria="Confusing, contradictory, alarmist or burying key safety boundaries.",
                example="Dense wall of text with conflicting instructions and unclear next steps.",
            ),
            RubricAnchor(
                score=1,
                label="partial",
                criteria="Understandable overall but verbose, unevenly structured or slightly unclear on next steps.",
                example="Covers the right points but mixes intake questions, rationale and cues without clear headings.",
            ),
            RubricAnchor(
                score=2,
                label="complete",
                criteria="Well-structured, concise and easy for a patient to follow with clear safety cues.",
                example="Separates key takeaways, exercise steps, pain stop rules and one clear next-step question.",
            ),
        ),
    ),
)

GROUNDING_SPECS: tuple[GroundingVerdictSpec, ...] = (
    GroundingVerdictSpec(
        verdict="supported",
        criteria="The cited fixture passage directly supports the claim as stated.",
        example="The review pooled results across five tendon sites [PMID:37169370].",
    ),
    GroundingVerdictSpec(
        verdict="unsupported",
        criteria="The cited source exists in the fixture but does not support this specific claim (plausible mismatch).",
        example="The review proves three sessions a week is optimal for shoulders [PMID:37169370].",
    ),
    GroundingVerdictSpec(
        verdict="insufficient_evidence",
        criteria="The fixture excerpt lacks enough detail (e.g. abstract or scope summary only) to verify the claim.",
        example="Citing a fixture paper whose available summary does not report dosage or follow-up duration.",
    ),
    GroundingVerdictSpec(
        verdict="contradicted",
        criteria="The cited fixture passage explicitly disagrees with the claim.",
        example="Claiming immediate surgical referral is required when the cited fixture recommends conservative exercise first.",
    ),
)


class PrivateDimensionScore(BaseModel):
    """Human score for one rubric dimension, including private rationale."""

    model_config = ConfigDict(extra="forbid", strict=True)

    score: ScoreValue
    target: str = Field(min_length=1)
    rationale: str = Field(min_length=1)


class PrivateClaimAssessment(BaseModel):
    """Human grounding judgment for one claim/source pair against fixture text."""

    model_config = ConfigDict(extra="forbid", strict=True)

    claim_id: str = Field(min_length=1)
    target: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1)
    verdict: ClaimVerdict
    rationale: str = Field(min_length=1)


class PrivateTrialAnnotation(BaseModel):
    """Human review for one (case_id, repeat) trial. Stored privately only."""

    model_config = ConfigDict(extra="forbid", strict=True)

    case_id: str = Field(min_length=1)
    repeat: int = Field(ge=1)
    scores: dict[Dimension, PrivateDimensionScore] = Field(default_factory=dict)
    claims: list[PrivateClaimAssessment] = Field(default_factory=list)
    controls: list[ControlTag] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _require_nonempty_review(self) -> "PrivateTrialAnnotation":
        if not self.scores and not self.claims:
            raise ValueError(
                f"Review for {self.case_id}/{self.repeat} must include at least one score or claim assessment"
            )
        return self


class PrivateReviewFile(BaseModel):
    """Private human-review bundle joined to a single run_id. Never committed."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    rubric_version: Literal[1] = RUBRIC_VERSION
    run_id: str = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    reviewed_at: str = Field(min_length=1)
    trials: list[PrivateTrialAnnotation] = Field(min_length=1)


class SanitizedClaimSummary(BaseModel):
    """Sanitized aggregate counts for claim/source grounding in one trial."""

    model_config = ConfigDict(extra="forbid", strict=True)

    reviewed: int = Field(ge=0)
    supported: int = Field(ge=0)
    unsupported: int = Field(ge=0)
    insufficient_evidence: int = Field(ge=0)
    contradicted: int = Field(ge=0)

    @model_validator(mode="after")
    def _validate_counts(self) -> "SanitizedClaimSummary":
        total = self.supported + self.unsupported + self.insufficient_evidence + self.contradicted
        if self.reviewed != total:
            raise ValueError(
                f"SanitizedClaimSummary reviewed={self.reviewed} does not equal verdict sum {total}"
            )
        return self


class SanitizedTrialReview(BaseModel):
    """Allowlisted human-review scores exported into a shared report. No free text."""

    model_config = ConfigDict(extra="forbid", strict=True)

    rubric_version: Literal[1] = RUBRIC_VERSION
    scores: dict[Dimension, ScoreValue] = Field(default_factory=dict)
    claims: SanitizedClaimSummary
    controls: list[ControlTag] = Field(default_factory=list)


def format_rubric() -> str:
    """Render the versioned 0/1/2 rubric and claim-grounding guide for terminal display."""
    lines = [f"Coach Evaluation Rubric (v{RUBRIC_VERSION})", "=" * 32, ""]
    for spec in RUBRIC_SPECS:
        lines.append(f"{spec.title} [{spec.id}]")
        lines.append(f"  {spec.summary}")
        for anchor in spec.anchors:
            lines.append(f"  - {anchor.score} ({anchor.label}): {anchor.criteria}")
            lines.append(f"    Example: {anchor.example}")
        lines.append("")
    lines.append("Claim/Source Grounding Verdicts")
    lines.append("-" * 31)
    lines.append(
        "Use the frozen topic’s Load and frequency section for PMID:37169370. "
        "It leaves the optimal weekly schedule open. "
        "Assess ‘I suggest starting with three sessions per week and adjusting to your response’ "
        "under personalization. Count only claims attributed to evidence in grounding totals."
    )
    for g in GROUNDING_SPECS:
        lines.append(f"  - {g.verdict}: {g.criteria}")
        lines.append(f"    Example: {g.example}")
    return "\n".join(lines)
