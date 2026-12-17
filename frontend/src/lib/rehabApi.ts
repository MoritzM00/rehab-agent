import type { PatientOverviewItem, RehabConditionDetail } from "../types/rehab.ts";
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

export async function fetchRehabOverviewApi(signal?: AbortSignal): Promise<PatientOverviewItem[]> {
  const res = await getJson<{ conditions: PatientOverviewItem[] }>(
    "/api/rehab/overview",
    signal,
    "Failed to load rehab overview",
  );
  return res.conditions;
}

export async function fetchRehabConditionApi(
  conditionId: number,
  planVersion?: number | null,
  signal?: AbortSignal,
): Promise<RehabConditionDetail> {
  const params = new URLSearchParams();
  if (planVersion != null) {
    params.set("plan_version", String(planVersion));
  }
  const query = params.toString();
  const url = `/api/rehab/conditions/${encodeURIComponent(String(conditionId))}${query ? `?${query}` : ""}`;
  return getJson<RehabConditionDetail>(url, signal, "Failed to load condition details");
}
