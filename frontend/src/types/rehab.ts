/** Response types for the read-only `/api/rehab` endpoints. */

export type ConditionStatus = "active" | "monitoring" | "resolved";

export interface PlanOverviewSummary {
  id: number;
  version: number;
  title: string;
  cited_source_count: number;
  created_at: string;
}

export interface LastCheckinSummary {
  created_at: string;
  pain_during: number | null;
  pain_24h: number | null;
  aggravating_factors: string;
}

export interface PatientOverviewItem {
  condition_id: number;
  diagnosis: string;
  body_area: string;
  side: string;
  status: ConditionStatus | (string & {});
  doctor_precautions: string;
  equipment: string;
  onset_notes: string;
  updated_at: string;
  latest_plan: PlanOverviewSummary | null;
  last_checkin: LastCheckinSummary | null;
}

export interface ConditionRecord {
  id: number;
  diagnosis: string;
  body_area: string;
  side: string;
  onset_notes: string;
  doctor_precautions: string;
  equipment: string;
  status: ConditionStatus | (string & {});
  created_at: string;
  updated_at: string;
}

export interface LinkedPaperRecord {
  cache_key: string;
  pmid: string | null;
  doi: string | null;
  title: string;
  authors: string;
  journal: string;
  pub_year: string;
  pub_types: string;
  url: string;
}

export interface VerifiedVideoRecord {
  video_id: string;
  title: string;
  channel_id: string;
  channel_title: string;
  published_at: string;
  duration_seconds: number | null;
  url: string;
  is_trusted_channel: boolean;
}

export interface PlanRecord {
  id: number;
  condition_id: number;
  version: number;
  title: string;
  understanding_md: string;
  action_plan_md: string;
  cited_sources: string[];
  verified_sources: LinkedPaperRecord[];
  verified_videos: VerifiedVideoRecord[];
  created_at: string;
}

export interface PlanVersionSummary {
  id: number;
  version: number;
  title: string;
  created_at: string;
}

export interface CheckinRecord {
  id: number;
  condition_id: number;
  pain_during: number | null;
  pain_24h: number | null;
  completed_summary: string;
  aggravating_factors: string;
  notes: string;
  created_at: string;
}

export interface RehabConditionDetail {
  condition: ConditionRecord;
  plan: PlanRecord | null;
  plan_history: PlanVersionSummary[];
  /** Ordered newest-first from SQLite. */
  recent_checkins: CheckinRecord[];
}
