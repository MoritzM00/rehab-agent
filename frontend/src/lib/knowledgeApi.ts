import type {
  DetailKind,
  ExerciseDetail,
  ExerciseListItem,
  KnowledgeDetail,
  KnowledgeHit,
  KnowledgeScope,
  TopicDetail,
  TopicListItem,
} from "../types/knowledge.ts";
import { extractHttpError } from "./sse.ts";

async function getJson<T>(
  url: string,
  signal: AbortSignal | undefined,
  fallback: string,
): Promise<T> {
  const res = await fetch(url, { signal });
  if (!res.ok) {
    throw new Error(await extractHttpError(res, fallback));
  }
  return (await res.json()) as T;
}

export async function fetchKnowledgeListsApi(
  signal?: AbortSignal,
): Promise<{ topics: TopicListItem[]; exercises: ExerciseListItem[] }> {
  const [topicsRes, exercisesRes] = await Promise.all([
    getJson<{ topics: TopicListItem[] }>("/api/knowledge/topics", signal, "Failed to load topics"),
    getJson<{ exercises: ExerciseListItem[] }>(
      "/api/knowledge/exercises",
      signal,
      "Failed to load exercise cards",
    ),
  ]);
  return { topics: topicsRes.topics, exercises: exercisesRes.exercises };
}

export async function searchKnowledgeApi(
  query: string,
  scope: KnowledgeScope,
  signal?: AbortSignal,
): Promise<KnowledgeHit[]> {
  const params = new URLSearchParams({ q: query, scope, limit: "25" });
  const res = await getJson<{ hits: KnowledgeHit[] }>(
    `/api/knowledge/search?${params.toString()}`,
    signal,
    "Search failed",
  );
  return res.hits;
}

export async function fetchKnowledgeDetailApi(
  kind: DetailKind,
  slug: string,
  signal?: AbortSignal,
): Promise<KnowledgeDetail> {
  const encoded = encodeURIComponent(slug);
  if (kind === "topic") {
    const data = await getJson<TopicDetail>(
      `/api/knowledge/topics/${encoded}`,
      signal,
      "Failed to load topic",
    );
    return { kind, data };
  }
  const data = await getJson<ExerciseDetail>(
    `/api/knowledge/exercises/${encoded}`,
    signal,
    "Failed to load exercise card",
  );
  return { kind, data };
}
