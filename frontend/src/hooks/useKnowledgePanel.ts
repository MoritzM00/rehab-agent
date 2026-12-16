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

const OPEN_STORAGE_KEY = "rehab-agent-knowledge-panel-open";
const SEARCH_DEBOUNCE_MS = 250;

export type AsyncState<T> =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; error: string };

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

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

/** Fetch `load` whenever `key` changes (null = idle), aborting stale requests. */
function useAsync<T>(
  key: string | null,
  load: (signal: AbortSignal) => Promise<T>,
  delayMs = 0,
): AsyncState<T> {
  const [state, setState] = useState<AsyncState<T>>({ status: "idle" });

  // biome-ignore lint/correctness/useExhaustiveDependencies: `key` fully determines `load`.
  useEffect(() => {
    if (key === null) {
      setState({ status: "idle" });
      return;
    }
    const controller = new AbortController();
    setState({ status: "loading" });
    const timer = setTimeout(() => {
      load(controller.signal).then(
        (data) => {
          if (!controller.signal.aborted) setState({ status: "ready", data });
        },
        (err: unknown) => {
          if (!controller.signal.aborted && !isAbort(err)) {
            setState({ status: "error", error: errorMessage(err) });
          }
        },
      );
    }, delayMs);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [key]);

  return state;
}

export interface KnowledgePanelState {
  open: boolean;
  toggleOpen: () => void;
  setOpen: (open: boolean) => void;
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

  const trimmed = query.trim();

  const lists = useAsync<KnowledgeLists>(
    open ? `lists:${refreshSeq}` : null,
    fetchKnowledgeListsApi,
  );

  const results = useAsync<KnowledgeHit[]>(
    open && trimmed ? `search:${refreshSeq}:${scope}:${trimmed}` : null,
    (signal) => searchKnowledgeApi(trimmed, scope, signal),
    SEARCH_DEBOUNCE_MS,
  );

  const detail = useAsync<KnowledgeDetail>(
    open && selection ? `detail:${refreshSeq}:${selection.kind}:${selection.slug}` : null,
    (signal) =>
      selection
        ? fetchKnowledgeDetailApi(selection.kind, selection.slug, signal)
        : Promise.reject(new Error("No selection")),
  );

  const setOpen = useCallback((next: boolean) => setOpenState(next), []);
  const toggleOpen = useCallback(() => setOpenState((prev) => !prev), []);
  const refresh = useCallback(() => setRefreshSeq((n) => n + 1), []);

  return {
    open,
    toggleOpen,
    setOpen,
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
