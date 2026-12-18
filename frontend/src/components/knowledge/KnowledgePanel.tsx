import { type CSSProperties, type ReactElement, type RefObject, useEffect, useRef } from "react";
import type { KnowledgePanelState } from "../../hooks/useKnowledgePanel.ts";
import type { RehabPanelState } from "../../hooks/useRehabPanel.ts";
import { MIN_PANEL_WIDTH, useResizablePanel } from "../../hooks/useResizablePanel.ts";
import type { KnowledgeScope } from "../../types/knowledge.ts";
import { ArrowLeftIcon, CloseIcon, RefreshIcon, SearchIcon } from "../Icons.tsx";
import { RehabTab } from "../rehab/RehabTab.tsx";
import { KnowledgeDetailView } from "./KnowledgeDetailView.tsx";
import { BrowseLists, SearchResults } from "./KnowledgeLists.tsx";

const SCOPES: readonly { value: KnowledgeScope; label: string }[] = [
  { value: "all", label: "All" },
  { value: "topics", label: "Topics" },
  { value: "exercises", label: "Exercises" },
  { value: "videos", label: "Videos" },
  { value: "papers", label: "Papers" },
];

const WIDTH_STORAGE_KEY = "rehab-agent-knowledge-panel-width";

type PanelStyle = CSSProperties & {
  "--kp-width"?: string;
};

interface KnowledgePanelProps {
  panel: KnowledgePanelState;
  rehab: RehabPanelState;
  searchInputRef: RefObject<HTMLInputElement | null>;
  onPrefillPrompt: (prompt: string) => void;
}

export function KnowledgePanel({
  panel,
  rehab,
  searchInputRef,
  onPrefillPrompt,
}: KnowledgePanelProps): ReactElement | null {
  const {
    open,
    setOpen,
    activeTab,
    setActiveTab,
    query,
    setQuery,
    scope,
    setScope,
    lists,
    results,
    selection,
    select,
    detail,
    refresh,
  } = panel;

  const panelRef = useRef<HTMLElement>(null);
  const {
    width,
    effectiveWidth,
    maxWidth,
    resizing,
    resetWidth,
    handlePointerDown,
    handleKeyDown,
  } = useResizablePanel(panelRef, WIDTH_STORAGE_KEY, open);

  const inDetailView = activeTab === "knowledge" && selection !== null;

  useEffect(() => {
    if (!open || !inDetailView) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        select(null);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, inDetailView, select]);

  if (!open) return null;

  const detailTitle = selection
    ? detail.status === "ready"
      ? detail.data.data.title
      : selection.kind === "topic"
        ? "Topic"
        : "Exercise Card"
    : "Knowledge";

  const panelStyle: PanelStyle | undefined =
    width !== null ? { "--kp-width": `${width}px` } : undefined;

  const handleRefresh = () => {
    if (activeTab === "rehab") {
      rehab.refresh();
    } else {
      refresh();
    }
  };

  return (
    <>
      <div className="kp-backdrop" aria-hidden="true" onClick={() => setOpen(false)} />
      <aside
        ref={panelRef}
        id="knowledge-panel"
        className="kp-panel"
        style={panelStyle}
        aria-label="Local knowledge base"
      >
        <hr
          className={`kp-resize-handle${resizing ? " dragging" : ""}`}
          aria-orientation="vertical"
          aria-label="Resize knowledge panel"
          aria-controls="knowledge-panel"
          aria-valuemin={MIN_PANEL_WIDTH}
          aria-valuemax={maxWidth}
          aria-valuenow={effectiveWidth}
          tabIndex={0}
          title="Drag to resize · Double-click to reset"
          onPointerDown={handlePointerDown}
          onDoubleClick={resetWidth}
          onKeyDown={handleKeyDown}
        />
        <div className="kp-header">
          <div className="kp-header-left">
            {inDetailView ? (
              <>
                <button
                  type="button"
                  className="icon-btn kp-icon-btn"
                  aria-label="Back to knowledge list"
                  title="Back (Esc)"
                  onClick={() => select(null)}
                >
                  <ArrowLeftIcon />
                </button>
                <h2 className="kp-title" title={detailTitle}>
                  {detailTitle}
                </h2>
              </>
            ) : (
              <div className="kp-tab-switch" role="tablist" aria-label="Side panel view">
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "rehab"}
                  className={`kp-tab-btn${activeTab === "rehab" ? " active" : ""}`}
                  onClick={() => setActiveTab("rehab")}
                >
                  My Rehab
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "knowledge"}
                  className={`kp-tab-btn${activeTab === "knowledge" ? " active" : ""}`}
                  onClick={() => setActiveTab("knowledge")}
                >
                  Knowledge
                </button>
              </div>
            )}
          </div>

          <div className="kp-header-actions">
            <button
              type="button"
              className="icon-btn kp-icon-btn"
              aria-label={activeTab === "rehab" ? "Refresh my rehab" : "Refresh knowledge base"}
              title="Refresh"
              onClick={handleRefresh}
            >
              <RefreshIcon />
            </button>
            <button
              type="button"
              className="icon-btn kp-icon-btn"
              aria-label="Close knowledge panel"
              title="Close panel"
              onClick={() => setOpen(false)}
            >
              <CloseIcon />
            </button>
          </div>
        </div>

        {activeTab === "knowledge" && selection === null ? (
          <div className="kp-controls">
            <div className="kp-search-wrap">
              <SearchIcon className="kp-search-icon" />
              <input
                ref={searchInputRef}
                type="text"
                className="kp-search-input"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search topics, exercises, videos, papers…"
                aria-label="Search local knowledge"
                maxLength={200}
                autoComplete="off"
                spellCheck={false}
              />
              {query ? (
                <button
                  type="button"
                  className="kp-clear-btn"
                  aria-label="Clear search"
                  onClick={() => {
                    setQuery("");
                    searchInputRef.current?.focus();
                  }}
                >
                  <CloseIcon />
                </button>
              ) : null}
            </div>

            <fieldset className="kp-scopes" aria-label="Filter knowledge scope">
              {SCOPES.map((item) => {
                const active = scope === item.value;
                return (
                  <button
                    key={item.value}
                    type="button"
                    className={`kp-scope-chip${active ? " active" : ""}`}
                    aria-pressed={active}
                    onClick={() => setScope(item.value)}
                  >
                    {item.label}
                  </button>
                );
              })}
            </fieldset>
          </div>
        ) : null}

        <div className="kp-body">
          {activeTab === "rehab" ? (
            <RehabTab rehab={rehab} onPrefillPrompt={onPrefillPrompt} />
          ) : selection !== null ? (
            <KnowledgeDetailView detail={detail} onPrefillPrompt={onPrefillPrompt} />
          ) : query.trim() ? (
            <SearchResults results={results} query={query} onSelect={select} />
          ) : (
            <BrowseLists lists={lists} scope={scope} onSelect={select} />
          )}
        </div>
      </aside>
    </>
  );
}
