/** Response types for the read-only `/api/knowledge` endpoints. */

export type KnowledgeScope = "all" | "topics" | "exercises" | "videos" | "papers";
export type KnowledgeEntityType = "topic" | "exercise" | "video" | "paper";
export type DetailKind = "topic" | "exercise";

export interface TopicListItem {
  slug: string;
  title: string;
  evidence_tier: string;
  revision: number;
  source_count: number;
  last_verified_at: string;
  age_days: number | null;
  is_stale: boolean;
  is_low_evidence: boolean;
  freshness_warning: string | null;
}

export interface TopicDetail extends TopicListItem {
  markdown: string;
}

export interface ExerciseListItem {
  slug: string;
  title: string;
  body_area: string;
  equipment: string;
  revision: number;
  demo_video_count: number;
  paper_count: number;
}

export interface ExerciseDetail extends ExerciseListItem {
  markdown: string;
}

export interface KnowledgeHit {
  entity_type: KnowledgeEntityType;
  id: string;
  title: string;
  snippet: string;
  badges: string[];
  url: string | null;
}

export type KnowledgeDetail =
  { kind: "topic"; data: TopicDetail } | { kind: "exercise"; data: ExerciseDetail };
