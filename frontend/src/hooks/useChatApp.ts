import { useCallback, useEffect, useRef, useState } from "react";
import {
  createSessionApi,
  executeSlashCommandApi,
  fetchCommandsApi,
  fetchHealthApi,
  fetchSessionMessagesApi,
  fetchSessionsApi,
} from "../lib/api.ts";
import { type AssistantTimelineItem, streamChatTurn } from "../lib/chatStream.ts";
import { isAbortError } from "../lib/http.ts";
import type {
  ApiChatMessage,
  SessionSummary,
  SlashCommandInfo,
  TimelineItem,
  UsageSummary,
} from "../types/api.ts";

const MISSING_KEY_BANNER =
  "GEMINI_API_KEY is missing in .env. Add your key and restart `rehab-agent web` to chat.";

export interface BannerState {
  message: string;
  isError: boolean;
}

let nextItemSeq = 1;
function makeItemId(prefix: string): string {
  nextItemSeq += 1;
  return `${prefix}-${nextItemSeq}`;
}

function syncUrlSession(sessionId: string): void {
  if (!sessionId || typeof window === "undefined") return;
  const url = new URL(window.location.href);
  url.searchParams.set("session", sessionId);
  window.history.replaceState({}, "", url);
}

function toTimelineItems(messages: readonly ApiChatMessage[]): TimelineItem[] {
  return messages.map((msg) => {
    if (msg.role === "user") {
      return {
        id: makeItemId("user"),
        kind: "user",
        text: msg.text || "",
      };
    }
    return {
      id: makeItemId("assistant"),
      kind: "assistant",
      text: msg.text || "",
      tool_calls: Array.isArray(msg.tool_calls) ? msg.tool_calls : [],
    };
  });
}

export function useChatApp(focusComposer: () => void) {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [items, setItems] = useState<TimelineItem[]>([]);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [modelId, setModelId] = useState("");
  const [apiKeyConfigured, setApiKeyConfigured] = useState(true);
  const [banner, setBanner] = useState<BannerState | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [commandRunning, setCommandRunning] = useState(false);
  const [commands, setCommands] = useState<SlashCommandInfo[]>([]);
  const [kbSlugs, setKbSlugs] = useState<string[]>([]);
  const [exerciseSlugs, setExerciseSlugs] = useState<string[]>([]);
  const [scrollSignal, setScrollSignal] = useState({ seq: 0, force: false });

  const sessionIdRef = useRef<string | null>(null);
  const streamingRef = useRef(false);
  const commandRunningRef = useRef(false);
  const usageRef = useRef<UsageSummary | null>(null);
  const apiKeyConfiguredRef = useRef(true);
  const sessionLoadSeqRef = useRef(0);
  const sessionLoadAbortRef = useRef<AbortController | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);

  sessionIdRef.current = sessionId;
  streamingRef.current = streaming;
  commandRunningRef.current = commandRunning;
  usageRef.current = usage;
  apiKeyConfiguredRef.current = apiKeyConfigured;

  const requestScroll = useCallback((force = false) => {
    setScrollSignal((prev) => ({ seq: prev.seq + 1, force }));
  }, []);

  const showBanner = useCallback((message: string, isError = false) => {
    setBanner(message ? { message, isError } : null);
  }, []);

  const fetchHealth = useCallback(async () => {
    const data = await fetchHealthApi();
    if (!data) return;
    setModelId(data.model_id || "");
    const configured = Boolean(data.api_key_configured);
    setApiKeyConfigured(configured);
    apiKeyConfiguredRef.current = configured;
    if (!configured) {
      showBanner(MISSING_KEY_BANNER, false);
    }
  }, [showBanner]);

  const fetchSessions = useCallback(async (): Promise<SessionSummary[]> => {
    const data = await fetchSessionsApi();
    if (!data) return [];
    const list = Array.isArray(data.sessions) ? data.sessions : [];
    setSessions(list);
    return list;
  }, []);

  const fetchCommands = useCallback(async () => {
    const data = await fetchCommandsApi();
    if (!data) return;
    setCommands(Array.isArray(data.commands) ? data.commands : []);
    setKbSlugs(Array.isArray(data.kb_slugs) ? data.kb_slugs : []);
    setExerciseSlugs(Array.isArray(data.exercise_slugs) ? data.exercise_slugs : []);
  }, []);

  const selectSession = useCallback(
    async (nextSessionId: string): Promise<boolean> => {
      const reqSeq = ++sessionLoadSeqRef.current;
      sessionLoadAbortRef.current?.abort();
      const controller = new AbortController();
      sessionLoadAbortRef.current = controller;

      try {
        const data = await fetchSessionMessagesApi(nextSessionId, controller.signal);
        if (reqSeq !== sessionLoadSeqRef.current) return false;
        if (!data) {
          showBanner(`Could not load session '${nextSessionId}'.`, true);
          return false;
        }
        sessionIdRef.current = nextSessionId;
        setSessionId(nextSessionId);
        syncUrlSession(nextSessionId);
        showBanner(apiKeyConfiguredRef.current ? "" : MISSING_KEY_BANNER, false);
        const messages = Array.isArray(data.messages) ? data.messages : [];
        setItems(toTimelineItems(messages));
        setUsage(data.usage ?? null);
        requestScroll(true);
        return true;
      } catch (err) {
        if (isAbortError(err)) {
          return false;
        }
        if (reqSeq === sessionLoadSeqRef.current) {
          showBanner(`Could not load session '${nextSessionId}'.`, true);
        }
        return false;
      }
    },
    [requestScroll, showBanner],
  );

  const createNewSession = useCallback(
    async (optionalName = ""): Promise<boolean> => {
      try {
        const data = await createSessionApi(optionalName);
        if (!data) {
          showBanner("Failed to create a new session.", true);
          return false;
        }
        const ok = await selectSession(data.session_id);
        focusComposer();
        return ok;
      } catch {
        showBanner("Failed to create a new session.", true);
        return false;
      }
    },
    [focusComposer, selectSession, showBanner],
  );

  const runSlashCommand = useCallback(
    async (rawCommand: string) => {
      const targetSessionId = sessionIdRef.current;
      if (!rawCommand || streamingRef.current || commandRunningRef.current || !targetSessionId) {
        return;
      }
      const startLoadSeq = sessionLoadSeqRef.current;
      commandRunningRef.current = true;
      setCommandRunning(true);

      try {
        const data = await executeSlashCommandApi(targetSessionId, rawCommand);
        if (
          streamingRef.current ||
          sessionIdRef.current !== targetSessionId ||
          sessionLoadSeqRef.current !== startLoadSeq
        ) {
          return;
        }

        if (
          (data.action === "switch_session" || data.action === "new_session") &&
          data.target_session_id
        ) {
          await selectSession(data.target_session_id);
          if (data.refresh_sessions) {
            await fetchSessions();
          }
          return;
        }

        setItems((prev) => [
          ...prev,
          { id: makeItemId("user"), kind: "user", text: rawCommand },
          {
            id: makeItemId("cmd"),
            kind: "command",
            title: data.title || "Command",
            markdown: data.markdown || "",
            status: data.status === "error" ? "error" : "ok",
          },
        ]);
        requestScroll(true);

        const lower = rawCommand.toLowerCase();
        const tasks: Promise<unknown>[] = [];
        if (data.refresh_sessions) tasks.push(fetchSessions());
        if (lower.startsWith("/kb") || lower.startsWith("/exercises")) tasks.push(fetchCommands());
        if (tasks.length > 0) {
          await Promise.all(tasks);
        }
      } catch (err) {
        if (
          streamingRef.current ||
          sessionIdRef.current !== targetSessionId ||
          sessionLoadSeqRef.current !== startLoadSeq
        ) {
          return;
        }
        const message =
          err instanceof Error && err.message ? err.message : "Failed to execute slash command.";
        setItems((prev) => [
          ...prev,
          { id: makeItemId("user"), kind: "user", text: rawCommand },
          {
            id: makeItemId("cmd"),
            kind: "command",
            title: "Command Error",
            markdown: message,
            status: "error",
          },
        ]);
        requestScroll(true);
      } finally {
        commandRunningRef.current = false;
        setCommandRunning(false);
        focusComposer();
      }
    },
    [fetchCommands, fetchSessions, focusComposer, requestScroll, selectSession],
  );

  const sendMessage = useCallback(
    async (text: string) => {
      const targetSessionId = sessionIdRef.current;
      if (!text || streamingRef.current || commandRunningRef.current || !targetSessionId) return;

      showBanner(apiKeyConfiguredRef.current ? "" : MISSING_KEY_BANNER, false);

      const userId = makeItemId("user");
      const assistantId = makeItemId("assistant");
      setItems((prev) => [
        ...prev,
        { id: userId, kind: "user", text },
        { id: assistantId, kind: "assistant", text: "", tool_calls: [], thinking: true },
      ]);
      requestScroll(true);

      const abortController = new AbortController();
      streamAbortRef.current = abortController;
      streamingRef.current = true;
      setStreaming(true);

      const previousTurnCount = Array.isArray(usageRef.current?.turns)
        ? usageRef.current.turns.length
        : 0;

      const updateAssistant = (updater: (item: AssistantTimelineItem) => AssistantTimelineItem) => {
        setItems((prev) =>
          prev.map((item) =>
            item.id === assistantId && item.kind === "assistant" ? updater(item) : item,
          ),
        );
      };

      try {
        await streamChatTurn({
          sessionId: targetSessionId,
          message: text,
          signal: abortController.signal,
          previousTurnCount,
          updateAssistant,
          onUsage: setUsage,
          onScroll: requestScroll,
        });
      } finally {
        streamAbortRef.current = null;
        streamingRef.current = false;
        setStreaming(false);
        try {
          await Promise.all([fetchSessions(), fetchCommands()]);
        } catch {
          // Non-fatal refresh error; still return focus to composer.
        }
        focusComposer();
      }
    },
    [fetchCommands, fetchSessions, focusComposer, requestScroll, showBanner],
  );

  const stopStreaming = useCallback(() => {
    streamAbortRef.current?.abort();
  }, []);

  const refreshSessions = useCallback(() => {
    fetchSessions().catch(() => {
      showBanner("Could not refresh sessions.", true);
    });
    if (sessionIdRef.current && !streamingRef.current) {
      void selectSession(sessionIdRef.current);
    }
  }, [fetchSessions, selectSession, showBanner]);

  const submitInput = useCallback(
    async (text: string) => {
      if (text.startsWith("/")) {
        await runSlashCommand(text);
        return;
      }
      await sendMessage(text);
    },
    [runSlashCommand, sendMessage],
  );

  useEffect(() => {
    let active = true;
    const bootstrap = async () => {
      try {
        const [, loadedSessions] = await Promise.all([
          fetchHealth(),
          fetchSessions(),
          fetchCommands(),
        ]);
        if (!active) return;

        const urlSession = new URLSearchParams(window.location.search).get("session");
        let loaded = false;
        if (urlSession) {
          loaded = await selectSession(urlSession);
        }
        if (!active) return;
        if (!loaded) {
          const first = loadedSessions[0];
          if (first) {
            await selectSession(first.session_id);
          } else {
            await createNewSession();
          }
        }
      } catch {
        if (active) {
          showBanner("Failed to connect to local rehab-agent server.", true);
        }
      } finally {
        if (active) {
          focusComposer();
        }
      }
    };

    void bootstrap();
    return () => {
      active = false;
      sessionLoadAbortRef.current?.abort();
      streamAbortRef.current?.abort();
    };
  }, [
    createNewSession,
    fetchCommands,
    fetchHealth,
    fetchSessions,
    focusComposer,
    selectSession,
    showBanner,
  ]);

  return {
    sessionId,
    sessions,
    items,
    usage,
    modelId,
    banner,
    streaming,
    commandRunning,
    commands,
    kbSlugs,
    exerciseSlugs,
    scrollSignal,
    selectSession,
    createNewSession,
    refreshSessions,
    submitInput,
    stopStreaming,
  };
}
