import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App.tsx";
import { ErrorBoundary } from "../components/ErrorBoundary.tsx";
import { type AssistantTimelineItem, streamChatTurn } from "../lib/chatStream.ts";
import { jsonResponse, sseResponse } from "./testHelpers.ts";

let flakyShouldThrow = false;
function FlakyChild() {
  if (flakyShouldThrow) {
    throw new Error("boom render");
  }
  return <div>Recovered UI</div>;
}

describe("App", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/");
    window.localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("bootstraps health/sessions/commands, runs slash commands, and streams SSE chat turns", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/health") {
        return jsonResponse({
          status: "ok",
          model_id: "gemini-test-model",
          api_key_configured: true,
        });
      }
      if (url === "/api/sessions" && method === "GET") {
        return jsonResponse({
          sessions: [
            {
              session_id: "knee-rehab",
              message_count: 0,
              total_tokens: 0,
              preview: "",
            },
          ],
        });
      }
      if (url === "/api/commands") {
        return jsonResponse({
          commands: [
            { name: "/help", arg_hint: "", description: "Show help" },
            { name: "/kb", arg_hint: "[slug]", description: "Topic KB" },
          ],
          kb_slugs: ["patellar-tendinopathy"],
          exercise_slugs: ["spanish-squat"],
        });
      }
      if (url === "/api/sessions/knee-rehab/messages") {
        return jsonResponse({
          session_id: "knee-rehab",
          messages: [],
          usage: {
            totals: {
              input_tokens: 0,
              output_tokens: 0,
              total_tokens: 0,
              latest_context_size: null,
            },
            turns: [],
          },
        });
      }
      if (url === "/api/sessions/knee-rehab/command" && method === "POST") {
        return jsonResponse({
          command: "/help",
          title: "Available Commands",
          markdown: "**Zero tokens** used.",
          status: "ok",
          action: "none",
          target_session_id: null,
          refresh_sessions: false,
        });
      }
      if (url === "/api/sessions/knee-rehab/chat" && method === "POST") {
        return sseResponse([
          'event: tool_start\ndata: {"tool_use_id":"t1","tool_name":"get_patient_overview","tool_input":{}}\n\n',
          'event: tool_end\ndata: {"tool_use_id":"t1","tool_name":"get_patient_overview","status":"ok","duration_ms":42,"result_preview":"ok"}\n\n',
          'event: text_delta\ndata: {"text":"Start with **isometrics**."}\n\n',
          'event: done\ndata: {"session_id":"knee-rehab","stop_reason":"end_turn","cancelled":false,"usage":{"totals":{"input_tokens":100,"output_tokens":50,"total_tokens":150,"latest_context_size":100},"turns":[{"input_tokens":100,"output_tokens":50,"context_size":100}]}}\n\n',
        ]);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(<App />);

    // Welcome state + topbar model badge & session pill.
    await waitFor(() => {
      expect(screen.getByText("gemini-test-model")).toBeInTheDocument();
      expect(screen.getByTitle("Switch or create a session")).toHaveTextContent("knee-rehab");
    });
    expect(screen.getByText("How’s your recovery going?")).toBeInTheDocument();
    expect(document.querySelector(".welcome-mark img")).toHaveAttribute("src", "/logo-mark.png");

    // Slash autocomplete + offline command execution.
    const textarea = screen.getByLabelText("Chat message");
    fireEvent.change(textarea, { target: { value: "/he" } });
    expect(screen.getByRole("option", { name: /\/help/i })).toBeInTheDocument();

    fireEvent.keyDown(textarea, { key: "Enter" });
    await waitFor(() => {
      expect(screen.getByText("Available Commands")).toBeInTheDocument();
      expect(screen.getByText("Local · 0 tokens")).toBeInTheDocument();
      expect(screen.getByText("Zero tokens")).toBeInTheDocument();
    });

    // Send a streaming chat message with tool card + markdown + usage footer.
    fireEvent.change(textarea, { target: { value: "What should I do today?" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    await waitFor(() => {
      expect(screen.getByText("get_patient_overview")).toBeInTheDocument();
      expect(screen.getByText("42ms")).toBeInTheDocument();
      expect(screen.getByText("isometrics")).toBeInTheDocument();
      expect(screen.getByText(/tokens: 100 in · 50 out · ctx 100/)).toBeInTheDocument();
      expect(screen.getByText(/ctx 100 · total 150 tok/)).toBeInTheDocument();
    });
    expect(
      document.querySelector(".message-row.assistant:not(.command-row) .assistant-avatar img"),
    ).toHaveAttribute("src", "/logo-mark.png");

    // Theme toggle switches dataset.theme.
    const themeBtn = screen.getByLabelText("Toggle color theme");
    const before = document.documentElement.dataset.theme;
    fireEvent.click(themeBtn);
    expect(document.documentElement.dataset.theme).not.toBe(before);

    expect(fetchMock).toHaveBeenCalled();
  });

  it("shows missing API key warning banner when unconfigured", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/health") {
        return jsonResponse({
          status: "ok",
          model_id: "gemini-test",
          api_key_configured: false,
        });
      }
      if (url === "/api/sessions") {
        return jsonResponse({ sessions: [] });
      }
      if (url === "/api/commands") {
        return jsonResponse({ commands: [], kb_slugs: [], exercise_slugs: [] });
      }
      if (url === "/api/sessions" || url.startsWith("/api/sessions/")) {
        return jsonResponse({ session_id: "session-new", messages: [], usage: null });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("GEMINI_API_KEY is missing in .env");
    });
  });

  it("preserves composer draft until a session is ready and clears invalid-URL fallback errors", async () => {
    window.history.replaceState({}, "", "/?session=missing-session");
    let resolveSessions!: (resp: Response) => void;
    const sessionsPromise = new Promise<Response>((resolve) => {
      resolveSessions = resolve;
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/health") {
        return jsonResponse({ status: "ok", model_id: "gemini-test", api_key_configured: true });
      }
      if (url === "/api/sessions") {
        return sessionsPromise;
      }
      if (url === "/api/commands") {
        return jsonResponse({ commands: [], kb_slugs: [], exercise_slugs: [] });
      }
      if (url === "/api/sessions/missing-session/messages") {
        return jsonResponse({ detail: "Invalid session" }, 400);
      }
      if (url === "/api/sessions/fallback-session/messages") {
        return jsonResponse({ session_id: "fallback-session", messages: [], usage: null });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });

    render(<App />);

    // Typing and pressing Enter before bootstrap completes must NOT wipe the input.
    const textarea = screen.getByLabelText("Chat message") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "My unsent draft" } });
    fireEvent.keyDown(textarea, { key: "Enter" });
    expect(textarea.value).toBe("My unsent draft");
    expect(screen.getByLabelText("Send message")).toBeDisabled();

    resolveSessions(
      jsonResponse({
        sessions: [
          { session_id: "fallback-session", message_count: 0, total_tokens: 0, preview: "" },
        ],
      }),
    );

    await waitFor(() => {
      expect(screen.getByTitle("Switch or create a session")).toHaveTextContent("fallback-session");
    });
    expect(document.getElementById("status-banner")).toHaveAttribute("hidden");
    expect(screen.getByLabelText("Send message")).not.toBeDisabled();
  });

  it("flushes pending markdown before tool_start so rAF does not clear thinking state", async () => {
    const queuedFrames: FrameRequestCallback[] = [];
    vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((cb) => {
      queuedFrames.push(cb);
      return queuedFrames.length;
    });
    vi.spyOn(globalThis, "cancelAnimationFrame").mockImplementation(() => {
      queuedFrames.length = 0;
    });

    const enc = new TextEncoder();
    let streamController!: ReadableStreamDefaultController<Uint8Array>;
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller;
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    );

    let state: AssistantTimelineItem = {
      id: "a1",
      kind: "assistant",
      text: "",
      tool_calls: [],
      thinking: true,
    };

    const turnPromise = streamChatTurn({
      sessionId: "s1",
      message: "hi",
      signal: new AbortController().signal,
      previousTurnCount: 0,
      updateAssistant: (updater) => {
        state = updater(state);
      },
      onUsage: vi.fn(),
      onScroll: vi.fn(),
    });

    streamController.enqueue(
      enc.encode(
        'event: text_delta\ndata: {"text":"Checking your plan"}\n\n' +
          'event: tool_start\ndata: {"tool_use_id":"t1","tool_name":"get_patient_overview","tool_input":{}}\n\n',
      ),
    );

    await waitFor(() => {
      expect(state.tool_calls).toHaveLength(1);
    });
    // Flushed before tool_start, so no stale rAF remains to clobber thinking=true.
    expect(queuedFrames).toHaveLength(0);
    expect(state.text).toBe("Checking your plan");
    expect(state.thinking).toBe(true);

    streamController.enqueue(enc.encode('event: done\ndata: {"cancelled":false}\n\n'));
    streamController.close();
    await turnPromise;
    expect(state.thinking).toBe(false);
  });

  it("renders ErrorBoundary fallback on crash and recovers on retry", () => {
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    flakyShouldThrow = true;

    render(
      <ErrorBoundary>
        <FlakyChild />
      </ErrorBoundary>,
    );

    expect(screen.getByRole("alert")).toHaveTextContent("Something went wrong");
    expect(screen.getByText("boom render")).toBeInTheDocument();

    flakyShouldThrow = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByText("Recovered UI")).toBeInTheDocument();
    consoleSpy.mockRestore();
  });
});
