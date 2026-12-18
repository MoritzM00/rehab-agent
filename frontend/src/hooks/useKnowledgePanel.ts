import { useCallback, useEffect, useState } from "react";
import {
  fetchKnowledgeDetailApi,
  fetchKnowledgeListsApi,
  searchKnowledgeApi,
} from "../lib/knowledgeApi.ts";
import type {
  DetailKind,
  ExerciseListItem,
  KnowledgeDetail,
  KnowledgeHit,
  KnowledgeScope,
  TopicListItem,
} from "../types/knowledge.ts";
import { type AsyncState, useAsync } from "./useAsync.ts";

export type { AsyncState };

export type SidePanelTab = "rehab" | "knowledge";

const OPEN_STORAGE_KEY = "rehab-agent-knowledge-panel-open";
const TAB_STORAGE_KEY = "rehab-agent-panel-tab";
const SEARCH_DEBOUNCE_MS = 250;

export interface KnowledgeLists {
  topics: TopicListItem[];
  exercises: ExerciseListItem[];
}

export interface KnowledgeSelection {
  kind: DetailKind;
  slug: string;
}

function readInitialOpen(): boolean {
  try {
    return localStorage.getItem(OPEN_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function readInitialTab(): SidePanelTab {
  try {
    const raw = localStorage.getItem(TAB_STORAGE_KEY);
    return raw === "rehab" ? "rehab" : "knowledge";
  } catch {
    return "knowledge";
  }
}

export interface KnowledgePanelState {
  open: boolean;
  toggleOpen: () => void;
  setOpen: (open: boolean) => void;
  activeTab: SidePanelTab;
  setActiveTab: (tab: SidePanelTab) => void;
  query: string;
  setQuery: (query: string) => void;
  scope: KnowledgeScope;
  setScope: (scope: KnowledgeScope) => void;
  lists: AsyncState<KnowledgeLists>;
  results: AsyncState<KnowledgeHit[]>;
  selection: KnowledgeSelection | null;
  select: (selection: KnowledgeSelection | null) => void;
  detail: AsyncState<KnowledgeDetail>;
  refresh: () => void;
}

export function useKnowledgePanel(): KnowledgePanelState {
  const [open, setOpenState] = useState(readInitialOpen);
  const [activeTab, setActiveTabState] = useState<SidePanelTab>(readInitialTab);
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<KnowledgeScope>("all");
  const [selection, setSelection] = useState<KnowledgeSelection | null>(null);
  const [refreshSeq, setRefreshSeq] = useState(0);

  useEffect(() => {
    try {
      localStorage.setItem(OPEN_STORAGE_KEY, open ? "1" : "0");
    } catch {
      // Ignore storage quota / privacy mode errors.
    }
  }, [open]);

  useEffect(() => {
    try {
      localStorage.setItem(TAB_STORAGE_KEY, activeTab);
    } catch {
      // Ignore storage quota / privacy mode errors.
    }
  }, [activeTab]);

  const knowledgeActive = open && activeTab === "knowledge";
  const trimmed = query.trim();

  const lists = useAsync<KnowledgeLists>(knowledgeActive ? "lists" : null, fetchKnowledgeListsApi, {
    refreshKey: refreshSeq,
  });

  const results = useAsync<KnowledgeHit[]>(
    knowledgeActive && trimmed ? `search:${scope}:${trimmed}` : null,
    (signal) => searchKnowledgeApi(trimmed, scope, signal),
    { delayMs: SEARCH_DEBOUNCE_MS, refreshKey: refreshSeq },
  );

  const detail = useAsync<KnowledgeDetail>(
    knowledgeActive && selection ? `detail:${selection.kind}:${selection.slug}` : null,
    (signal) =>
      selection
        ? fetchKnowledgeDetailApi(selection.kind, selection.slug, signal)
        : Promise.reject(new Error("No selection")),
    { refreshKey: refreshSeq },
  );

  const setOpen = useCallback((next: boolean) => setOpenState(next), []);
  const toggleOpen = useCallback(() => setOpenState((prev) => !prev), []);
  const setActiveTab = useCallback((tab: SidePanelTab) => {
    setActiveTabState(tab);
    if (tab !== "knowledge") {
      setSelection(null);
    }
  }, []);
  const refresh = useCallback(() => setRefreshSeq((n) => n + 1), []);

  return {
    open,
    toggleOpen,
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
    select: setSelection,
    detail,
    refresh,
  };
}
