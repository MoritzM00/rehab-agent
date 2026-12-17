import { type ReactElement, useState } from "react";
import type { RehabPanelState } from "../../hooks/useRehabPanel.ts";
import { ClipboardIcon, ShieldIcon } from "../Icons.tsx";
import { StatusLine } from "../knowledge/KnowledgeLists.tsx";
import { PainTrendChart } from "./PainTrendChart.tsx";
import { type PlanPillar, PlanViewer } from "./PlanViewer.tsx";

interface RehabTabProps {
  rehab: RehabPanelState;
  onPrefillPrompt: (prompt: string) => void;
}

function statusClass(status: string): string {
  if (status === "active") return "rehab-status-active";
  if (status === "monitoring") return "rehab-status-monitoring";
  return "rehab-status-resolved";
}

function formatSide(side: string): string | null {
  const clean = side.trim().toLowerCase();
  if (!clean || clean === "unspecified") return null;
  return clean;
}

export function RehabTab({ rehab, onPrefillPrompt }: RehabTabProps): ReactElement {
  const [pillar, setPillar] = useState<PlanPillar>("why");
  const {
    overview,
    selectedConditionId,
    selectCondition,
    selectedPlanVersion,
    selectPlanVersion,
    detail,
  } = rehab;

  if (overview.status === "idle" || overview.status === "loading") {
    return <StatusLine text="Loading your rehab profile…" />;
  }
  if (overview.status === "error") {
    return <StatusLine text={overview.error} isError />;
  }

  const conditions = overview.data;
  if (conditions.length === 0) {
    return (
      <div className="rehab-empty-state">
        <div className="rehab-empty-icon" aria-hidden="true">
          <ClipboardIcon />
        </div>
        <h3 className="rehab-empty-title">No saved rehab profile yet</h3>
        <p className="rehab-empty-copy">
          Once you share a clinician-diagnosed condition with Coach, your doctor precautions, pain
          trend, and 2-pillar rehab plan will stay pinned right here (0 tokens).
        </p>
        <button
          type="button"
          className="rehab-primary-btn"
          onClick={() =>
            onPrefillPrompt(
              "I'd like to set up my rehab profile. My diagnosis is [condition] on my [left/right] side. My doctor's precautions are: [precautions]. Available equipment: [equipment].",
            )
          }
        >
          Share diagnosis with Coach
        </button>
      </div>
    );
  }

  return (
    <div className="rehab-tab">
      {conditions.length > 1 ? (
        <fieldset className="rehab-condition-selector" aria-label="Select condition">
          {conditions.map((item) => {
            const active = item.condition_id === selectedConditionId;
            const side = formatSide(item.side);
            return (
              <button
                key={item.condition_id}
                type="button"
                className={`rehab-condition-pill${active ? " active" : ""}`}
                aria-pressed={active}
                onClick={() => selectCondition(item.condition_id)}
              >
                <span className="rehab-condition-pill-title">
                  {item.diagnosis}
                  {side ? ` (${side})` : ""}
                </span>
                <span className={`rehab-status-badge ${statusClass(item.status)}`}>
                  {item.status}
                </span>
              </button>
            );
          })}
        </fieldset>
      ) : null}

      {detail.status === "idle" || detail.status === "loading" ? (
        <StatusLine text="Loading condition details…" />
      ) : detail.status === "error" ? (
        <StatusLine text={detail.error} isError />
      ) : (
        <ConditionContent
          detail={detail.data}
          selectedPlanVersion={selectedPlanVersion}
          onSelectPlanVersion={selectPlanVersion}
          pillar={pillar}
          onSelectPillar={setPillar}
          onPrefillPrompt={onPrefillPrompt}
        />
      )}
    </div>
  );
}

interface ConditionContentProps {
  detail: Extract<RehabPanelState["detail"], { status: "ready" }>["data"];
  selectedPlanVersion: number | null;
  onSelectPlanVersion: (version: number | null) => void;
  pillar: PlanPillar;
  onSelectPillar: (pillar: PlanPillar) => void;
  onPrefillPrompt: (prompt: string) => void;
}

function ConditionContent({
  detail,
  selectedPlanVersion,
  onSelectPlanVersion,
  pillar,
  onSelectPillar,
  onPrefillPrompt,
}: ConditionContentProps): ReactElement {
  const { condition, plan, plan_history, recent_checkins } = detail;
  const side = formatSide(condition.side);
  const precautions = condition.doctor_precautions.trim();

  return (
    <>
      <header className="rehab-cond-header">
        <div className="rehab-cond-title-row">
          <h3 className="rehab-cond-title">{condition.diagnosis}</h3>
          <span className={`rehab-status-badge ${statusClass(condition.status)}`}>
            {condition.status}
          </span>
        </div>
        <div className="rehab-meta-chips">
          <span className="kp-badge">{condition.body_area}</span>
          {side ? <span className="kp-badge">{side}</span> : null}
          {condition.equipment ? <span className="kp-badge">{condition.equipment}</span> : null}
        </div>
        {condition.onset_notes ? <p className="rehab-onset">{condition.onset_notes}</p> : null}
        <div className="rehab-quick-actions">
          <button
            type="button"
            className="rehab-action-btn"
            onClick={() =>
              onPrefillPrompt(
                `I'd like to log a check-in for my ${condition.diagnosis}. Pain during session: /10. Pain 24h after: /10. Completed: `,
              )
            }
          >
            Log check-in
          </button>
          <button
            type="button"
            className="rehab-action-btn"
            onClick={() =>
              onPrefillPrompt(
                `Can you review my recent check-ins and progress for my ${condition.diagnosis} and advise whether to hold, regress, or progress my plan?`,
              )
            }
          >
            Review progress
          </button>
        </div>
      </header>

      {precautions ? (
        <section className="rehab-precautions" aria-label="Doctor precautions">
          <div className="rehab-precautions-head">
            <ShieldIcon className="rehab-precautions-icon" />
            <h4 className="rehab-precautions-title">Doctor Precautions</h4>
          </div>
          <p className="rehab-precautions-body">{precautions}</p>
        </section>
      ) : null}

      <PainTrendChart checkins={recent_checkins} />

      <PlanViewer
        plan={plan}
        planHistory={plan_history}
        selectedVersion={selectedPlanVersion}
        onSelectVersion={onSelectPlanVersion}
        pillar={pillar}
        onSelectPillar={onSelectPillar}
        diagnosis={condition.diagnosis}
        onPrefillPrompt={onPrefillPrompt}
      />
    </>
  );
}
