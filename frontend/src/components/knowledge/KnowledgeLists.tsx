import { type ReactElement, useMemo, useState } from "react";
import type {
  AsyncState,
  KnowledgeLists,
  KnowledgeSelection,
} from "../../hooks/useKnowledgePanel.ts";
import { isSafeHttpUrl } from "../../lib/http.ts";
import type {
  ExerciseListItem,
  KnowledgeEntityType,
  KnowledgeHit,
  KnowledgeScope,
} from "../../types/knowledge.ts";
import { ExternalLinkIcon } from "../Icons.tsx";

const TYPE_LABELS: Record<KnowledgeEntityType, string> = {
  topic: "Topic",
  exercise: "Exercise",
  video: "Video",
  paper: "Paper",
};

export function humanizeTier(tier: string): string {
  return tier.replace(/_/g, " ");
}

interface RowProps {
  type: KnowledgeEntityType;
  title: string;
  snippet?: string;
  badges: string[];
}

function RowContent({ type, title, snippet, badges }: RowProps): ReactElement {
  const uniqueBadges = Array.from(new Set(badges));
  return (
    <>
      <span className="kp-row-head">
        <span className={`kp-type kp-type-${type}`}>{TYPE_LABELS[type]}</span>
        <span className="kp-row-title">{title}</span>
      </span>
      {snippet ? <span className="kp-row-snippet">{snippet}</span> : null}
      {uniqueBadges.length > 0 ? (
        <span className="kp-badges">
          {uniqueBadges.map((badge) => (
            <span key={badge} className="kp-badge">
              {badge}
            </span>
          ))}
        </span>
      ) : null}
    </>
  );
}

interface HitRowProps {
  hit: KnowledgeHit;
  onSelect: (selection: KnowledgeSelection) => void;
}

function HitRow({ hit, onSelect }: HitRowProps): ReactElement | null {
  const badges = hit.badges.map((b) => (hit.entity_type === "topic" ? humanizeTier(b) : b));
  const content = (
    <RowContent type={hit.entity_type} title={hit.title} snippet={hit.snippet} badges={badges} />
  );
  if (hit.entity_type === "topic" || hit.entity_type === "exercise") {
    const kind = hit.entity_type;
    return (
      <li>
        <button type="button" className="kp-row" onClick={() => onSelect({ kind, slug: hit.id })}>
          {content}
        </button>
      </li>
    );
  }
  if (!isSafeHttpUrl(hit.url)) {
    return (
      <li>
        <div className="kp-row kp-row-static">{content}</div>
      </li>
    );
  }
  return (
    <li>
      <a
        className="kp-row kp-row-link"
        href={hit.url}
        target="_blank"
        rel="noopener noreferrer"
        title={`Open ${TYPE_LABELS[hit.entity_type].toLowerCase()} in a new tab`}
      >
        {content}
        <ExternalLinkIcon className="kp-row-external" />
      </a>
    </li>
  );
}

function StatusLine({ text, isError = false }: { text: string; isError?: boolean }): ReactElement {
  return (
    <p className={`kp-status${isError ? " error" : ""}`} role={isError ? "alert" : "status"}>
      {text}
    </p>
  );
}

interface SearchResultsProps {
  results: AsyncState<KnowledgeHit[]>;
  query: string;
  onSelect: (selection: KnowledgeSelection) => void;
}

export function SearchResults({ results, query, onSelect }: SearchResultsProps): ReactElement {
  if (results.status === "idle" || results.status === "loading") {
    return <StatusLine text="Searching…" />;
  }
  if (results.status === "error") {
    return <StatusLine text={results.error} isError />;
  }
  if (results.data.length === 0) {
    return <StatusLine text={`No local matches for “${query.trim()}”.`} />;
  }
  return (
    <ul className="kp-list" aria-label="Search results">
      {results.data.map((hit) => (
        <HitRow key={`${hit.entity_type}:${hit.id}`} hit={hit} onSelect={onSelect} />
      ))}
    </ul>
  );
}

function normalizeBodyArea(area: string): string {
  const clean = area.trim().toLowerCase();
  return clean || "other";
}

function formatBodyAreaLabel(areaKey: string): string {
  return areaKey
    .split(/\s+/)
    .map((word) => (word ? word.charAt(0).toUpperCase() + word.slice(1) : ""))
    .join(" ");
}

interface ExerciseGroup {
  areaKey: string;
  label: string;
  items: ExerciseListItem[];
}

function groupExercisesByArea(exercises: readonly ExerciseListItem[]): ExerciseGroup[] {
  const byArea = new Map<string, ExerciseListItem[]>();
  for (const card of exercises) {
    const key = normalizeBodyArea(card.body_area);
    const list = byArea.get(key);
    if (list) {
      list.push(card);
    } else {
      byArea.set(key, [card]);
    }
  }
  return Array.from(byArea.entries())
    .sort(([a], [b]) => {
      if (a === "other" && b !== "other") return 1;
      if (b === "other" && a !== "other") return -1;
      return a.localeCompare(b);
    })
    .map(([areaKey, items]) => ({
      areaKey,
      label: formatBodyAreaLabel(areaKey),
      items,
    }));
}

interface ExerciseCardsSectionProps {
  exercises: readonly ExerciseListItem[];
  onSelect: (selection: KnowledgeSelection) => void;
}

function ExerciseCardsSection({ exercises, onSelect }: ExerciseCardsSectionProps): ReactElement {
  const [selectedArea, setSelectedArea] = useState<string>("all");
  const groups = useMemo(() => groupExercisesByArea(exercises), [exercises]);

  const effectiveArea =
    selectedArea !== "all" && groups.some((g) => g.areaKey === selectedArea) ? selectedArea : "all";
  const visibleGroups =
    effectiveArea === "all" ? groups : groups.filter((g) => g.areaKey === effectiveArea);
  const showGroupHeadings = effectiveArea === "all" && groups.length > 1;
  const visibleCount =
    effectiveArea === "all" ? exercises.length : (visibleGroups[0]?.items.length ?? 0);

  return (
    <section className="kp-section" aria-label="Exercise cards">
      <h3 className="kp-section-title">
        Exercise cards <span className="kp-count">{visibleCount}</span>
      </h3>
      {exercises.length === 0 ? (
        <StatusLine text="No exercise cards saved yet." />
      ) : (
        <>
          {groups.length > 1 ? (
            <fieldset className="kp-area-filters" aria-label="Filter exercise cards by body area">
              <button
                type="button"
                className={`kp-area-chip${effectiveArea === "all" ? " active" : ""}`}
                aria-pressed={effectiveArea === "all"}
                onClick={() => setSelectedArea("all")}
              >
                All ({exercises.length})
              </button>
              {groups.map((group) => {
                const active = effectiveArea === group.areaKey;
                return (
                  <button
                    key={group.areaKey}
                    type="button"
                    className={`kp-area-chip${active ? " active" : ""}`}
                    aria-pressed={active}
                    onClick={() => setSelectedArea(group.areaKey)}
                  >
                    {group.label} ({group.items.length})
                  </button>
                );
              })}
            </fieldset>
          ) : null}

          {visibleGroups.map((group) => (
            <div key={group.areaKey} className="kp-area-group">
              {showGroupHeadings ? (
                <h4 className="kp-area-group-title">
                  {group.label} <span className="kp-count">{group.items.length}</span>
                </h4>
              ) : null}
              <ul className="kp-list">
                {group.items.map((card) => (
                  <li key={card.slug}>
                    <button
                      type="button"
                      className="kp-row"
                      onClick={() => onSelect({ kind: "exercise", slug: card.slug })}
                    >
                      <RowContent
                        type="exercise"
                        title={card.title}
                        badges={[
                          showGroupHeadings ? "" : card.body_area,
                          card.equipment,
                          card.demo_video_count ? `${card.demo_video_count} videos` : "",
                          card.paper_count ? `${card.paper_count} papers` : "",
                        ].filter(Boolean)}
                      />
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </>
      )}
    </section>
  );
}

interface BrowseListsProps {
  lists: AsyncState<KnowledgeLists>;
  scope: KnowledgeScope;
  onSelect: (selection: KnowledgeSelection) => void;
}

export function BrowseLists({ lists, scope, onSelect }: BrowseListsProps): ReactElement {
  if (scope === "videos" || scope === "papers") {
    return <StatusLine text={`Type to search cached ${scope}.`} />;
  }
  if (lists.status === "idle" || lists.status === "loading") {
    return <StatusLine text="Loading…" />;
  }
  if (lists.status === "error") {
    return <StatusLine text={lists.error} isError />;
  }

  const showTopics = scope === "all" || scope === "topics";
  const showExercises = scope === "all" || scope === "exercises";
  const { topics, exercises } = lists.data;

  return (
    <>
      {showTopics ? (
        <section className="kp-section" aria-label="Topic knowledge bases">
          <h3 className="kp-section-title">
            Topics <span className="kp-count">{topics.length}</span>
          </h3>
          {topics.length === 0 ? (
            <StatusLine text="No topic knowledge bases saved yet." />
          ) : (
            <ul className="kp-list">
              {topics.map((topic) => (
                <li key={topic.slug}>
                  <button
                    type="button"
                    className="kp-row"
                    onClick={() => onSelect({ kind: "topic", slug: topic.slug })}
                  >
                    <RowContent
                      type="topic"
                      title={topic.title}
                      badges={[
                        topic.is_stale ? "stale" : "fresh",
                        humanizeTier(topic.evidence_tier),
                        `${topic.source_count} sources`,
                      ]}
                    />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}
      {showExercises ? <ExerciseCardsSection exercises={exercises} onSelect={onSelect} /> : null}
    </>
  );
}

export { StatusLine };
