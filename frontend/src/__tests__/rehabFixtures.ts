import type { PatientOverviewItem, PlanRecord, RehabConditionDetail } from "../types/rehab.ts";

export function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function sseResponse(frames: string[]): Response {
  const enc = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) {
        controller.enqueue(enc.encode(frame));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

export const OVERVIEW_CONDITIONS: PatientOverviewItem[] = [
  {
    condition_id: 1,
    diagnosis: "Patellar Tendinopathy",
    body_area: "knee",
    side: "right",
    status: "active",
    doctor_precautions: "Avoid deep loaded squats past 90 degrees until cleared.",
    equipment: "Resistance bands, kettlebell",
    onset_notes: "Started after hill sprints",
    updated_at: "2026-06-12T10:00:00Z",
    latest_plan: {
      id: 12,
      version: 2,
      title: "Phase 2: Heavy Slow Resistance",
      cited_source_count: 2,
      created_at: "2026-06-10T09:00:00Z",
    },
    last_checkin: {
      created_at: "2026-06-12T08:00:00Z",
      pain_during: 2,
      pain_24h: 2,
      aggravating_factors: "None",
    },
  },
  {
    condition_id: 2,
    diagnosis: "Rotator Cuff Tendinopathy",
    body_area: "shoulder",
    side: "left",
    status: "monitoring",
    doctor_precautions: "",
    equipment: "Light dumbbell",
    onset_notes: "",
    updated_at: "2026-06-05T10:00:00Z",
    latest_plan: null,
    last_checkin: null,
  },
];

export const PLAN_V2: PlanRecord = {
  id: 12,
  condition_id: 1,
  version: 2,
  title: "Phase 2: Heavy Slow Resistance",
  understanding_md: "Slow heavy loading drives **tendon adaptation** safely.",
  action_plan_md: "- Tempo leg press 4x8\n- Isometric wall sit holds",
  cited_sources: ["PMID:32456789", "YT:e3Vid000001"],
  verified_sources: [
    {
      cache_key: "pmid:32456789",
      pmid: "32456789",
      doi: "10.2519/jospt.2020.0001",
      title: "Patellar Tendinopathy Guideline",
      authors: "Smith A",
      journal: "JOSPT",
      pub_year: "2020",
      pub_types: "Practice Guideline",
      url: "https://pubmed.ncbi.nlm.nih.gov/32456789/",
    },
    {
      cache_key: "doi:unsafe",
      pmid: null,
      doi: "10.1000/bad",
      title: "Unsafe Link Paper",
      authors: "Bad B",
      journal: "Test",
      pub_year: "2021",
      pub_types: "Review",
      url: "javascript:alert(1)",
    },
  ],
  verified_videos: [
    {
      video_id: "e3Vid000001",
      title: "Patellar Tendon Loading Demo",
      channel_id: "UC_E3",
      channel_title: "E3 Rehab",
      published_at: "2025-02-14",
      duration_seconds: 840,
      url: "https://www.youtube.com/watch?v=e3Vid000001",
      is_trusted_channel: true,
    },
  ],
  created_at: "2026-06-10T09:00:00Z",
};

export const CONDITION_1_V2: RehabConditionDetail = {
  condition: {
    id: 1,
    diagnosis: "Patellar Tendinopathy",
    body_area: "knee",
    side: "right",
    onset_notes: "Started after hill sprints",
    doctor_precautions: "Avoid deep loaded squats past 90 degrees until cleared.",
    equipment: "Resistance bands, kettlebell",
    status: "active",
    created_at: "2026-06-01T09:00:00Z",
    updated_at: "2026-06-12T10:00:00Z",
  },
  plan: PLAN_V2,
  plan_history: [
    {
      id: 12,
      version: 2,
      title: "Phase 2: Heavy Slow Resistance",
      created_at: "2026-06-10T09:00:00Z",
    },
    {
      id: 11,
      version: 1,
      title: "Phase 1: Isometric Analgesia",
      created_at: "2026-06-02T09:00:00Z",
    },
  ],
  recent_checkins: [
    {
      id: 102,
      condition_id: 1,
      pain_during: 2,
      pain_24h: 2,
      completed_summary: "Tempo leg press 4x8",
      aggravating_factors: "None today",
      notes: "Smooth reps",
      created_at: "2026-06-12T08:00:00Z",
    },
    {
      id: 101,
      condition_id: 1,
      pain_during: 5,
      pain_24h: 4,
      completed_summary: "Spanish squat 5x45s",
      aggravating_factors: "Stairs next morning",
      notes: "Slightly stiff",
      created_at: "2026-06-08T08:00:00Z",
    },
  ],
};

export const CONDITION_1_V1: RehabConditionDetail = {
  ...CONDITION_1_V2,
  plan: {
    ...PLAN_V2,
    id: 11,
    version: 1,
    title: "Phase 1: Isometric Analgesia",
    understanding_md: "Isometric holds reduce **acute tendon sensitivity**.",
    action_plan_md: "- Spanish squat holds 5x45s",
    verified_videos: [],
    created_at: "2026-06-02T09:00:00Z",
  },
};

export const CONDITION_2_DETAIL: RehabConditionDetail = {
  condition: {
    id: 2,
    diagnosis: "Rotator Cuff Tendinopathy",
    body_area: "shoulder",
    side: "left",
    onset_notes: "",
    doctor_precautions: "",
    equipment: "Light dumbbell",
    status: "monitoring",
    created_at: "2026-06-01T09:00:00Z",
    updated_at: "2026-06-05T10:00:00Z",
  },
  plan: null,
  plan_history: [],
  recent_checkins: [],
};
