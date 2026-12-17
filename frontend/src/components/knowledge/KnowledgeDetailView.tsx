import type { ReactElement } from "react";
import type { AsyncState } from "../../hooks/useKnowledgePanel.ts";
import type { KnowledgeDetail } from "../../types/knowledge.ts";
import { MarkdownProse } from "../MarkdownProse.tsx";
import { humanizeTier, StatusLine } from "./KnowledgeLists.tsx";

interface DetailMetaProps {
  detail: KnowledgeDetail;
  onPrefillPrompt?: (prompt: string) => void;
}

function DetailMeta({ detail, onPrefillPrompt }: DetailMetaProps): ReactElement {
  if (detail.kind === "topic") {
    const topic = detail.data;
    const age = topic.age_days != null ? `${topic.age_days}d ago` : "unknown date";
    return (
      <>
        <div className="kp-badges kp-detail-badges">
          <span className={`kp-badge ${topic.is_stale ? "warn" : "ok"}`}>
            {topic.is_stale ? "stale" : "fresh"}
          </span>
          <span className="kp-badge">{humanizeTier(topic.evidence_tier)}</span>
          <span className="kp-badge">r{topic.revision}</span>
          <span className="kp-badge">verified {age}</span>
        </div>
        {topic.freshness_warning ? <p className="kp-warning">{topic.freshness_warning}</p> : null}
        {onPrefillPrompt ? (
          <div className="kp-detail-actions">
            <button
              type="button"
              className="rehab-action-btn"
              onClick={() =>
                onPrefillPrompt(
                  `Using my saved knowledge base topic "${topic.title}", how does this apply to my current rehab plan?`,
                )
              }
            >
              Ask Coach about this
            </button>
            {topic.is_stale ? (
              <button
                type="button"
                className="rehab-action-btn warn"
                onClick={() =>
                  onPrefillPrompt(
                    `Please refresh the stale knowledge base topic "${topic.title}" (slug: ${topic.slug}) with updated evidence.`,
                  )
                }
              >
                Refresh stale topic
              </button>
            ) : null}
          </div>
        ) : null}
      </>
    );
  }
  const card = detail.data;
  return (
    <>
      <div className="kp-badges kp-detail-badges">
        <span className="kp-badge">{card.body_area}</span>
        <span className="kp-badge">r{card.revision}</span>
        <span className="kp-badge">{card.demo_video_count} videos</span>
        <span className="kp-badge">{card.paper_count} papers</span>
      </div>
      {onPrefillPrompt ? (
        <div className="kp-detail-actions">
          <button
            type="button"
            className="rehab-action-btn"
            onClick={() =>
              onPrefillPrompt(
                `How should I fit "${card.title}" into my current rehab plan, and what cues or dosage should I start with?`,
              )
            }
          >
            Ask Coach about this
          </button>
        </div>
      ) : null}
    </>
  );
}

export function KnowledgeDetailView({
  detail,
  onPrefillPrompt,
}: {
  detail: AsyncState<KnowledgeDetail>;
  onPrefillPrompt?: (prompt: string) => void;
}): ReactElement {
  if (detail.status === "idle" || detail.status === "loading") {
    return <StatusLine text="Loading…" />;
  }
  if (detail.status === "error") {
    return <StatusLine text={detail.error} isError />;
  }
  return (
    <article className="kp-detail" aria-label={detail.data.data.title}>
      <DetailMeta detail={detail.data} onPrefillPrompt={onPrefillPrompt} />
      <MarkdownProse source={detail.data.data.markdown} className="kp-markdown" />
    </article>
  );
}
