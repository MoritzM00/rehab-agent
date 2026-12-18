import type { ReactElement } from "react";
import { isSafeHttpUrl } from "../../lib/http.ts";
import type { PlanRecord, PlanVersionSummary } from "../../types/rehab.ts";
import { ExternalLinkIcon } from "../Icons.tsx";
import { MarkdownProse } from "../MarkdownProse.tsx";
import { formatShortDate } from "./formatDate.ts";

export type PlanPillar = "why" | "exercises";

interface PlanViewerProps {
  plan: PlanRecord | null;
  planHistory: readonly PlanVersionSummary[];
  selectedVersion: number | null;
  onSelectVersion: (version: number | null) => void;
  pillar: PlanPillar;
  onSelectPillar: (pillar: PlanPillar) => void;
  diagnosis: string;
  onPrefillPrompt: (prompt: string) => void;
}

export function PlanViewer({
  plan,
  planHistory,
  selectedVersion,
  onSelectVersion,
  pillar,
  onSelectPillar,
  diagnosis,
  onPrefillPrompt,
}: PlanViewerProps): ReactElement {
  if (!plan) {
    return (
      <section className="rehab-card" aria-label="Rehab plan">
        <div className="rehab-card-head">
          <h3 className="rehab-section-heading">Rehab Plan</h3>
        </div>
        <p className="rehab-empty-note">No rehab plan saved yet for this condition.</p>
        <button
          type="button"
          className="rehab-action-btn"
          onClick={() =>
            onPrefillPrompt(
              `Please build a 2-pillar rehab plan (The Why + The Exercises) for my ${diagnosis}.`,
            )
          }
        >
          Ask Coach to build plan
        </button>
      </section>
    );
  }

  const currentVersion = selectedVersion ?? plan.version;
  const hasSources = plan.verified_sources.length > 0 || plan.verified_videos.length > 0;

  return (
    <section className="rehab-card" aria-label="Rehab plan">
      <div className="rehab-plan-header">
        <div className="rehab-plan-title-wrap">
          <h3 className="rehab-plan-title">{plan.title}</h3>
          <span className="rehab-plan-meta">
            v{plan.version} · {formatShortDate(plan.created_at)}
          </span>
        </div>

        {planHistory.length > 1 ? (
          <select
            className="rehab-version-select"
            aria-label="Plan version"
            value={String(currentVersion)}
            onChange={(e) => {
              const next = Number(e.target.value);
              if (Number.isFinite(next) && next >= 1) {
                const latestVersion = planHistory[0]?.version;
                onSelectVersion(
                  latestVersion !== undefined && next === latestVersion ? null : next,
                );
              }
            }}
          >
            {planHistory.map((item) => (
              <option key={item.id} value={String(item.version)}>
                v{item.version} · {formatShortDate(item.created_at)}
              </option>
            ))}
          </select>
        ) : null}
      </div>

      <div className="rehab-pillar-tabs" role="tablist" aria-label="Rehab plan pillars">
        <button
          type="button"
          role="tab"
          aria-selected={pillar === "why"}
          className={`rehab-pillar-tab${pillar === "why" ? " active" : ""}`}
          onClick={() => onSelectPillar("why")}
        >
          The Why
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={pillar === "exercises"}
          className={`rehab-pillar-tab${pillar === "exercises" ? " active" : ""}`}
          onClick={() => onSelectPillar("exercises")}
        >
          The Exercises
        </button>
      </div>

      <div className="rehab-plan-body" role="tabpanel">
        <MarkdownProse
          source={pillar === "why" ? plan.understanding_md : plan.action_plan_md}
          className="kp-markdown rehab-plan-md"
        />
      </div>

      {hasSources ? (
        <section className="rehab-sources-footer" aria-label="Verified plan sources">
          <span className="rehab-sources-label">Verified sources</span>
          <ul className="rehab-sources-list">
            {plan.verified_sources.map((paper) => {
              const cite = paper.pmid
                ? `PMID:${paper.pmid}`
                : paper.doi
                  ? `DOI:${paper.doi}`
                  : paper.journal;
              const label = [paper.title, cite, paper.pub_year].filter(Boolean).join(" · ");
              return (
                <li key={paper.cache_key}>
                  {isSafeHttpUrl(paper.url) ? (
                    <a
                      href={paper.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="rehab-source-link"
                    >
                      <span className="kp-type kp-type-paper">Paper</span>
                      <span className="rehab-source-text">{label}</span>
                      <ExternalLinkIcon className="rehab-source-ext" />
                    </a>
                  ) : (
                    <span className="rehab-source-static">
                      <span className="kp-type kp-type-paper">Paper</span>
                      <span className="rehab-source-text">{label}</span>
                    </span>
                  )}
                </li>
              );
            })}
            {plan.verified_videos.map((video) => {
              const label = [video.title, video.channel_title].filter(Boolean).join(" · ");
              return (
                <li key={video.video_id}>
                  {isSafeHttpUrl(video.url) ? (
                    <a
                      href={video.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="rehab-source-link"
                    >
                      <span className="kp-type kp-type-video">Video</span>
                      <span className="rehab-source-text">{label}</span>
                      <ExternalLinkIcon className="rehab-source-ext" />
                    </a>
                  ) : (
                    <span className="rehab-source-static">
                      <span className="kp-type kp-type-video">Video</span>
                      <span className="rehab-source-text">{label}</span>
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      ) : null}
    </section>
  );
}
