import { useCallback, useEffect, useState } from "react";
import { fetchRehabConditionApi, fetchRehabOverviewApi } from "../lib/rehabApi.ts";
import type { PatientOverviewItem, RehabConditionDetail } from "../types/rehab.ts";
import { type AsyncState, useAsync } from "./useAsync.ts";

export interface RehabPanelState {
  overview: AsyncState<PatientOverviewItem[]>;
  selectedConditionId: number | null;
  selectCondition: (conditionId: number) => void;
  selectedPlanVersion: number | null;
  selectPlanVersion: (version: number | null) => void;
  detail: AsyncState<RehabConditionDetail>;
  refresh: () => void;
}

export function useRehabPanel(active: boolean): RehabPanelState {
  const [selectedConditionId, setSelectedConditionId] = useState<number | null>(null);
  const [selectedPlanVersion, setSelectedPlanVersion] = useState<number | null>(null);
  const [refreshSeq, setRefreshSeq] = useState(0);

  const overview = useAsync<PatientOverviewItem[]>(
    active ? "rehab-overview" : null,
    fetchRehabOverviewApi,
    { refreshKey: refreshSeq },
  );

  // Resolve the active condition ID synchronously when overview loads so detail fetches immediately.
  const overviewConditions = overview.status === "ready" ? overview.data : null;
  const firstConditionId = overviewConditions?.[0]?.condition_id ?? null;
  const effectiveConditionId =
    overviewConditions === null || firstConditionId === null
      ? null
      : selectedConditionId !== null &&
          overviewConditions.some((c) => c.condition_id === selectedConditionId)
        ? selectedConditionId
        : firstConditionId;
  const conditionChanged =
    selectedConditionId !== null && effectiveConditionId !== selectedConditionId;
  const effectivePlanVersion = conditionChanged ? null : selectedPlanVersion;

  useEffect(() => {
    if (overviewConditions === null) return;
    if (effectiveConditionId !== selectedConditionId) {
      setSelectedConditionId(effectiveConditionId);
      setSelectedPlanVersion(null);
    }
  }, [overviewConditions, effectiveConditionId, selectedConditionId]);

  const detail = useAsync<RehabConditionDetail>(
    active && effectiveConditionId !== null
      ? `rehab-detail:${effectiveConditionId}:${effectivePlanVersion ?? "latest"}`
      : null,
    (signal) =>
      effectiveConditionId !== null
        ? fetchRehabConditionApi(effectiveConditionId, effectivePlanVersion, signal)
        : Promise.reject(new Error("No condition selected")),
    { refreshKey: refreshSeq },
  );

  const selectCondition = useCallback((conditionId: number) => {
    setSelectedConditionId(conditionId);
    setSelectedPlanVersion(null);
  }, []);

  const selectPlanVersion = useCallback((version: number | null) => {
    setSelectedPlanVersion(version);
  }, []);

  const refresh = useCallback(() => setRefreshSeq((n) => n + 1), []);

  return {
    overview,
    selectedConditionId: effectiveConditionId,
    selectCondition,
    selectedPlanVersion: effectivePlanVersion,
    selectPlanVersion,
    detail,
    refresh,
  };
}
