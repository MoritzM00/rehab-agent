import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App.tsx";

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function sseResponse(frames: string[]): Response {
  const enc = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) {
        controller.enqueue(enc.encode(frame));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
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
});
