"""TypedDict domain models for local storage, literature records, and Topic KBs."""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

EvidenceTier = Literal[
    "clinical_practice_guideline",
    "systematic_review_or_meta_analysis",
    "clinical_study_or_review",
    "general_literature",
]

PaperSource = Literal["local_cache", "pubmed", "crossref"]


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


class PaperRecord(PaperBase):
    abstract: str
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


class PlanRecord(TypedDict):
    id: int
    condition_id: int
    version: int
    title: str
    understanding_md: str
    action_plan_md: str
    cited_sources: list[str]
    verified_sources: list[LinkedPaperRecord]
    created_at: str


class PlanVersionSummary(TypedDict):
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
    evidence_tier: str
    review_after_days: int
    revision: int
    last_verified_at: str
    created_at: str
    updated_at: str
    source_count: int


class KBTopicRecord(KBTopicRow):
    sources: list[LinkedPaperRecord]


class VerifiedSourceSummary(TypedDict):
    citation: str
    title: str
    pub_year: str
    pub_types: str
    url: str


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
    evidence_tier: str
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
    content_md: str


class KBSaveResult(TypedDict):
    slug: str
    topic: str
    file_path: str
    revision: int
    evidence_tier: str
    last_verified_at: str
    review_after_days: int
    source_count: int
    verified_sources: list[VerifiedSourceSummary]
    freshness_warning: str | None
    size_warning: str | None
