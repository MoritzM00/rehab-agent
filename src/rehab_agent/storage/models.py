"""TypedDict domain models for local storage, literature records, and Topic KBs."""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

EvidenceTier = Literal[
    "clinical_practice_guideline",
    "systematic_review_or_meta_analysis",
    "clinical_study_or_review",
    "general_literature",
    "trusted_channel_video",
]

VALID_EVIDENCE_TIERS: frozenset[str] = frozenset(
    {
        "clinical_practice_guideline",
        "systematic_review_or_meta_analysis",
        "clinical_study_or_review",
        "general_literature",
        "trusted_channel_video",
    }
)

PaperSource = Literal["local_cache", "pubmed", "crossref"]
EvidenceDepth = Literal["full_text", "abstract_only"]
VideoSource = Literal["local_cache", "youtube_api", "oembed"]
SearchEntityType = Literal["topic", "exercise", "video", "paper"]
SearchScope = Literal["all", "topics", "exercises", "videos", "papers"]


class VideoChapter(TypedDict):
    time: str
    seconds: int
    title: str
    url: str


class TrustedChannelRecord(TypedDict):
    id: int
    name: str
    handle: str
    channel_id: str
    focus: str
    created_at: str
    updated_at: str


class VideoBase(TypedDict):
    video_id: str
    title: str
    channel_id: str
    channel_title: str
    published_at: str
    duration_seconds: int | None
    url: str
    is_trusted_channel: bool


class VideoRecord(VideoBase):
    description: str
    chapters: list[VideoChapter]
    transcript: str
    transcript_language: str
    extracted_citations: list[str]
    fetched_at: NotRequired[str]


class VideoSearchItem(VideoBase):
    citation: str
    duration_display: str
    chapters_count: int
    chapters: list[VideoChapter]
    extracted_citations: list[str]
    description_snippet: str


class YouTubeSearchResult(TypedDict):
    query: str
    search_mode: str
    trusted_channels_searched: list[str]
    channels_searched: NotRequired[list[str]]
    count: int
    videos: list[VideoSearchItem]


class VerifiedVideoSummary(TypedDict):
    citation: str
    video_id: str
    title: str
    channel_title: str
    published_at: str
    duration_seconds: int | None
    is_trusted_channel: bool
    url: str


class PaperBase(TypedDict):
    pmid: str | None
    doi: str | None
    title: str
    authors: str
    journal: str
    pub_year: str
    pub_types: str
    url: str


class LinkedPaperRecord(PaperBase):
    cache_key: str
    evidence_depth: NotRequired[EvidenceDepth]


class PaperRecord(PaperBase):
    abstract: str
    pmcid: NotRequired[str]
    has_pmc_full_text: NotRequired[bool]
    full_text: NotRequired[str]
    cache_key: NotRequired[str]
    fetched_at: NotRequired[str]


class PubMedSearchResult(TypedDict):
    query: str
    search_mode: str
    count: int
    papers: list[PaperRecord]


class ConditionRecord(TypedDict):
    id: int
    diagnosis: str
    body_area: str
    side: str
    onset_notes: str
    doctor_precautions: str
    equipment: str
    status: str
    created_at: str
    updated_at: str


class PlanExercisePrescription(TypedDict):
    id: NotRequired[str]
    dose: NotRequired[dict[str, object]]
    constraint_ids: NotRequired[list[str]]
    claim_ids: NotRequired[list[str]]
    equipment: NotRequired[list[str]]
    rationale: NotRequired[str]
    checkin_ids: NotRequired[list[int]]
    exercise_slug: str
    prescription: str
    effort_pain_target: str
    why_this_exercise: str
    notes: str
    regression_override: str
    progression_override: str


CriterionKind = Literal["goal", "entry", "exit", "hold", "regression", "stop"]


PROTECTIVE_CRITERIA: frozenset[CriterionKind] = frozenset({"hold", "regression", "stop"})


class PhaseCriterion(TypedDict):
    id: str
    kind: CriterionKind
    description: str
    reference_ids: list[str]
    requires_clearance: bool


class PlanPhase(TypedDict):
    criteria: NotRequired[list[PhaseCriterion]]
    schema_version: NotRequired[Literal[2]]
    phase_id: NotRequired[str]
    review_date: NotRequired[str | None]
    name: str
    goal: str
    exercises: list[PlanExercisePrescription]


class PlanRecord(TypedDict):
    phase_warnings: NotRequired[list[str]]
    state: str
    audit_status: str
    id: int
    condition_id: int
    version: int
    title: str
    understanding_md: str
    action_plan_md: str
    phases: list[PlanPhase]
    cited_sources: list[str]
    verified_sources: list[LinkedPaperRecord]
    verified_videos: list[VideoBase]
    created_at: str


class PlanVersionSummary(TypedDict):
    state: str
    audit_status: str
    id: int
    version: int
    title: str
    created_at: str


class PlanOverviewSummary(TypedDict):
    id: int
    version: int
    title: str
    cited_source_count: int
    created_at: str


class CheckinRecord(TypedDict):
    id: int
    condition_id: int
    pain_during: int | None
    pain_24h: int | None
    completed_summary: str
    aggravating_factors: str
    notes: str
    created_at: str


class LastCheckinSummary(TypedDict):
    created_at: str
    pain_during: int | None
    pain_24h: int | None
    aggravating_factors: str


class PatientOverviewItem(TypedDict):
    condition_id: int
    diagnosis: str
    body_area: str
    side: str
    status: str
    doctor_precautions: str
    equipment: str
    onset_notes: str
    updated_at: str
    latest_plan: PlanOverviewSummary | None
    last_checkin: LastCheckinSummary | None


class ConditionDetails(TypedDict):
    condition: ConditionRecord
    latest_plan: PlanRecord | None
    plan_history: list[PlanVersionSummary]
    recent_checkins: list[CheckinRecord]


class PatientSnapshotItem(TypedDict):
    condition: ConditionRecord
    latest_plan: PlanRecord | None
    recent_checkins: list[CheckinRecord]


class KBTopicRow(TypedDict):
    slug: str
    topic: str
    file_path: str
    evidence_tier: EvidenceTier
    review_after_days: int
    revision: int
    last_verified_at: str
    created_at: str
    updated_at: str
    source_count: int


class KBTopicRecord(KBTopicRow):
    sources: list[LinkedPaperRecord]
    videos: list[VideoBase]


class VerifiedSourceSummary(TypedDict):
    citation: str
    title: str
    pub_year: str
    pub_types: str
    url: str
    evidence_depth: NotRequired[EvidenceDepth]


class FreshnessResult(TypedDict):
    age_days: int | None
    is_stale: bool
    is_low_evidence: bool
    freshness_warning: str | None


class KBTopicSummary(TypedDict):
    slug: str
    topic: str
    file_path: str
    revision: int
    evidence_tier: EvidenceTier
    source_count: int
    last_verified_at: str
    review_after_days: int
    age_days: int | None
    is_stale: bool
    is_low_evidence: bool
    freshness_warning: str | None


class KBTopicListItem(KBTopicSummary):
    file_exists: bool


class KBTopicDetail(KBTopicSummary):
    verified_sources: list[VerifiedSourceSummary]
    verified_videos: list[VerifiedVideoSummary]
    content_md: str


class KBSaveResult(TypedDict):
    slug: str
    topic: str
    file_path: str
    revision: int
    evidence_tier: EvidenceTier
    last_verified_at: str
    review_after_days: int
    source_count: int
    verified_sources: list[VerifiedSourceSummary]
    verified_videos: list[VerifiedVideoSummary]
    freshness_warning: str | None
    size_warning: str | None


class ExerciseVideoRecord(TypedDict):
    video_id: str
    citation: str
    title: str
    channel_title: str
    is_trusted_channel: bool
    start_seconds: int
    chapter_title: str
    url: str


class ExerciseCardSummary(TypedDict):
    slug: str
    name: str
    aliases: list[str]
    body_area: str
    target_tissues: str
    movement_pattern: str
    equipment: str
    revision: int
    demo_video_count: int
    paper_count: int
    updated_at: str


class ExerciseCardRecord(ExerciseCardSummary):
    why_it_helps: str
    cues: list[str]
    regressions: list[str]
    progressions: list[str]
    precautions: str
    demo_videos: list[ExerciseVideoRecord]
    verified_sources: list[LinkedPaperRecord]
    created_at: str


class KnowledgeSearchHit(TypedDict):
    entity_type: SearchEntityType
    entity_id: str
    title: str
    snippet: str
    score: float
    metadata: dict[str, object]
