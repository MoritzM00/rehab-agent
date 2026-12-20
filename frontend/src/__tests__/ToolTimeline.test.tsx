import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App.tsx";
import { MessageRow } from "../components/MessageRow.tsx";
import { ToolTimeline } from "../components/ToolTimeline.tsx";
import {
  extractToolOutcomes,
  formatToolArgSummary,
  formatToolLabel,
  getLiveStatusText,
  groupToolCalls,
} from "../lib/toolPresentation.ts";
import type { ToolCallRecord } from "../types/api.ts";
import { jsonResponse, sseResponse } from "./testHelpers.ts";

function makeCall(overrides: Partial<ToolCallRecord> = {}): ToolCallRecord {
  return {
    tool_use_id: "tu-1",
    tool_name: "get_patient_overview",
    tool_input: {},
    status: "ok",
    duration_ms: 45,
    error: null,
    result_preview: '{"status":"ok"}',
    agent: "rehab_agent",
    is_subagent: false,
    parent_tool_use_id: null,
    ...overrides,
  };
}

describe("toolPresentation helpers", () => {
  it("formats known Coach/Researcher tool labels and strips agent prefixes", () => {
    expect(formatToolLabel("get_patient_overview")).toBe("Reviewing patient overview");
    expect(formatToolLabel("research_topic")).toBe("Researching topic");
    expect(formatToolLabel("researcher:search_pubmed")).toBe("Searching PubMed");
    expect(formatToolLabel("researcher:fetch_paper_full_text")).toBe("Reading PMC full text");
    expect(formatToolLabel("researcher:get_youtube_video")).toBe("Inspecting YouTube video");
    expect(formatToolLabel("researcher:save_topic_kb")).toBe("Saving Topic KB");
    expect(formatToolLabel("read_topic_kb")).toBe("Reading Topic KB");
    expect(formatToolLabel("get_topic_kb")).toBe("Reading Topic KB");
    expect(formatToolLabel("get_exercise_card")).toBe("Reading Exercise Card");
    expect(formatToolLabel("plan_verifier:verify_plan")).toBe("Auditing plan safety");
    expect(formatToolLabel("researcher:custom_lookup_step")).toBe("Custom lookup step");
  });

  it("extracts concise one-line argument summaries without raw JSON braces", () => {
    expect(formatToolArgSummary({ query: "patellar tendinopathy", max_results: 5 })).toBe(
      "patellar tendinopathy",
    );
    expect(formatToolArgSummary({ topic: "achilles tendinopathy" })).toBe("achilles tendinopathy");
    expect(formatToolArgSummary({ slug: "spanish-squat" })).toBe("spanish-squat");
    expect(formatToolArgSummary({ title: "Phase 1 Load Plan", condition_id: 2 })).toBe(
      "Phase 1 Load Plan",
    );
    expect(formatToolArgSummary({ diagnosis: "Supraspinatus tendinopathy" })).toBe(
      "Supraspinatus tendinopathy",
    );
    expect(formatToolArgSummary({ pmid: "32456789" })).toBe("PMID:32456789");
    expect(formatToolArgSummary({ doi: "10.1136/bjsports-2020-102" })).toBe(
      "10.1136/bjsports-2020-102",
    );
    expect(formatToolArgSummary({ video_url_or_id: "dQw4w9WgXcQ" })).toBe("dQw4w9WgXcQ");
    expect(formatToolArgSummary({ condition_id: 4 })).toBe("condition #4");
    expect(formatToolArgSummary({})).toBe("");
    expect(formatToolArgSummary({ custom: "value" })).not.toContain("{");
  });

  it("groups sub-agent calls under explicit parent_tool_use_id, falls back to preceding research_topic, and keeps orphans top-level", () => {
    const calls: ToolCallRecord[] = [
      makeCall({ tool_use_id: "tu-overview", tool_name: "get_patient_overview" }),
      makeCall({
        tool_use_id: "tu-r1",
        tool_name: "research_topic",
        tool_input: { topic: "knee" },
      }),
      makeCall({
        tool_use_id: "tu-sub-1",
        tool_name: "researcher:search_pubmed",
        agent: "researcher",
        is_subagent: true,
        parent_tool_use_id: "tu-r1",
      }),
      makeCall({
        tool_use_id: "tu-r2",
        tool_name: "research_topic",
        tool_input: { topic: "ankle" },
      }),
      makeCall({
        tool_use_id: "tu-sub-fallback",
        tool_name: "researcher:search_youtube",
        agent: "researcher",
        is_subagent: true,
        parent_tool_use_id: undefined,
      }),
      makeCall({
        tool_use_id: "tu-orphan",
        tool_name: "researcher:fetch_paper_details",
        agent: "researcher",
        is_subagent: true,
        parent_tool_use_id: "tu-missing",
      }),
    ];

    const groups = groupToolCalls(calls);
    expect(groups.map((g) => g.call.tool_use_id)).toEqual([
      "tu-overview",
      "tu-r1",
      "tu-r2",
      "tu-orphan",
    ]);
    expect(groups[1]?.children.map((c) => c.tool_use_id)).toEqual(["tu-sub-1"]);
    expect(groups[2]?.children.map((c) => c.tool_use_id)).toEqual(["tu-sub-fallback"]);
    expect(groups[3]?.children).toEqual([]);
  });

  it("computes live status strings preferring the active sub-agent step", () => {
    expect(getLiveStatusText([])).toBe("Thinking…");

    const coachRunning = [makeCall({ tool_name: "get_patient_overview", status: "running" })];
    expect(getLiveStatusText(coachRunning)).toBe("Reviewing patient overview…");

    const nestedRunning = [
      makeCall({ tool_use_id: "tu-r", tool_name: "research_topic", status: "running" }),
      makeCall({
        tool_use_id: "tu-s",
        tool_name: "researcher:search_pubmed",
        status: "running",
        agent: "researcher",
        is_subagent: true,
        parent_tool_use_id: "tu-r",
      }),
    ];
    expect(getLiveStatusText(nestedRunning)).toBe("Researcher · Searching PubMed…");

    const allDone = [makeCall({ status: "ok" })];
    expect(getLiveStatusText(allDone)).toBe("Thinking…");
  });

  it("extracts clickable and non-clickable outcome pills only for ok writes", () => {
    const outcomes = extractToolOutcomes([
      makeCall({
        tool_use_id: "1",
        tool_name: "researcher:save_topic_kb",
        tool_input: { topic: "Patellar Tendinopathy" },
        result_preview: '{"status":"saved","kb":{"slug":"patellar-tendinopathy","rev":1}}',
        status: "ok",
        is_subagent: true,
        agent: "researcher",
      }),
      makeCall({
        tool_use_id: "2",
        tool_name: "save_exercise_card",
        tool_input: { name: "Spanish Squat", slug: "spanish-squat" },
        result_preview: '{"status":"saved","exercise":{"slug":"spanish-squat"...',
        status: "ok",
      }),
      makeCall({
        tool_use_id: "3",
        tool_name: "save_rehab_plan",
        tool_input: { condition_id: 1, title: "Knee Phase 1" },
        status: "ok",
      }),
      makeCall({
        tool_use_id: "4",
        tool_name: "save_condition",
        tool_input: { diagnosis: "Patellar tendinopathy" },
        status: "ok",
      }),
      makeCall({
        tool_use_id: "5",
        tool_name: "log_checkin",
        tool_input: { condition_id: 1, pain_during: 3 },
        status: "ok",
      }),
      makeCall({
        tool_use_id: "6",
        tool_name: "save_topic_kb",
        tool_input: { slug: "failed-kb" },
        status: "error",
        error: "Unverified citation",
      }),
    ]);

    expect(outcomes).toEqual([
      {
        key: "topic:patellar-tendinopathy",
        label: "Saved Topic KB: patellar-tendinopathy",
        toolName: "save_topic_kb",
        target: { kind: "topic", slug: "patellar-tendinopathy" },
      },
      {
        key: "exercise:spanish-squat",
        label: "Saved Exercise: spanish-squat",
        toolName: "save_exercise_card",
        target: { kind: "exercise", slug: "spanish-squat" },
      },
      {
        key: "save_rehab_plan:1",
        label: "Saved Rehab Plan",
        toolName: "save_rehab_plan",
        target: { kind: "rehab", conditionId: 1 },
      },
      {
        key: "save_condition:saved condition: patellar tendinopathy",
        label: "Saved Condition: Patellar tendinopathy",
        toolName: "save_condition",
      },
      {
        key: "log_checkin:1",
        label: "Logged Check-in",
        toolName: "log_checkin",
      },
    ]);
  });

  it("keeps distinct condition saves and avoids regex fallthrough on valid JSON previews", () => {
    const outcomes = extractToolOutcomes([
      makeCall({
        tool_use_id: "p1",
        tool_name: "save_rehab_plan",
        tool_input: { condition_id: 1 },
        status: "ok",
      }),
      makeCall({
        tool_use_id: "p2",
        tool_name: "save_rehab_plan",
        tool_input: { condition_id: 2 },
        status: "ok",
      }),
      makeCall({
        tool_use_id: "kb-nested",
        tool_name: "save_topic_kb",
        tool_input: {},
        result_preview: '{"status":"saved","other":{"slug":"wrong-slug"}}',
        status: "ok",
      }),
    ]);

    expect(outcomes.map((o) => o.key)).toEqual([
      "save_rehab_plan:1",
      "save_rehab_plan:2",
      "save_topic_kb:kb-nested",
    ]);
  });
});

describe("ToolTimeline & MessageRow", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders nested Researcher steps, expandable details, and clickable outcome pills", () => {
    const onOpenKnowledge = vi.fn();
    const calls: ToolCallRecord[] = [
      makeCall({
        tool_use_id: "tu-overview",
        tool_name: "get_patient_overview",
        duration_ms: 35,
      }),
      makeCall({
        tool_use_id: "tu-research",
        tool_name: "research_topic",
        tool_input: { topic: "patellar tendinopathy" },
        duration_ms: 1850,
      }),
      makeCall({
        tool_use_id: "tu-sub-pubmed",
        tool_name: "researcher:search_pubmed",
        tool_input: { query: "patellar tendinopathy heavy slow resistance" },
        duration_ms: 700,
        agent: "researcher",
        is_subagent: true,
        parent_tool_use_id: "tu-research",
        result_preview: '{"count":3}',
      }),
      makeCall({
        tool_use_id: "tu-sub-kb",
        tool_name: "researcher:save_topic_kb",
        tool_input: { topic: "Patellar Tendinopathy", slug: "patellar-tendinopathy" },
        duration_ms: 500,
        agent: "researcher",
        is_subagent: true,
        parent_tool_use_id: "tu-research",
        result_preview: '{"status":"saved","kb":{"slug":"patellar-tendinopathy"}}',
      }),
      makeCall({
        tool_use_id: "tu-plan",
        tool_name: "save_rehab_plan",
        tool_input: { condition_id: 1, title: "Patellar Phase 1" },
        duration_ms: 90,
      }),
    ];

    render(<ToolTimeline toolCalls={calls} onOpenKnowledge={onOpenKnowledge} />);

    expect(screen.getByText("Reviewing patient overview")).toBeInTheDocument();
    expect(screen.getByText("Researching topic")).toBeInTheDocument();
    expect(screen.getByText("2 steps · 1.2s")).toBeInTheDocument();
    expect(screen.getByText("Searching PubMed")).toBeInTheDocument();
    expect(screen.getByText("Saving Topic KB")).toBeInTheDocument();
    expect(screen.getByText("Saving rehab plan")).toBeInTheDocument();

    const subGroup = document.querySelector(".tool-subagent-group");
    expect(subGroup).toHaveAttribute("data-parent-tool-use-id", "tu-research");
    expect(subGroup?.querySelectorAll(".tool-card.nested")).toHaveLength(2);

    // Summary lines do not display raw JSON braces.
    const summaries = Array.from(document.querySelectorAll(".tool-card > summary")).map(
      (el) => el.textContent ?? "",
    );
    for (const text of summaries) {
      expect(text).not.toContain("{");
      expect(text).not.toContain("}");
    }

    // Clicking the Topic KB outcome pill invokes onOpenKnowledge with the target slug.
    const kbPill = screen.getByRole("button", { name: /Saved Topic KB: patellar-tendinopathy/i });
    fireEvent.click(kbPill);
    expect(onOpenKnowledge).toHaveBeenCalledWith({
      kind: "topic",
      slug: "patellar-tendinopathy",
    });

    // Saved Rehab Plan outcome pill opens My Rehab directly for that condition.
    const planPill = screen.getByRole("button", { name: /Saved Rehab Plan/i });
    fireEvent.click(planPill);
    expect(onOpenKnowledge).toHaveBeenCalledWith({
      kind: "rehab",
      conditionId: 1,
    });
  });

  it("displays live Researcher step status in MessageRow thinking indicator", () => {
    render(
      <MessageRow
        item={{
          id: "a-1",
          kind: "assistant",
          text: "",
          thinking: true,
          tool_calls: [
            makeCall({
              tool_use_id: "tu-r",
              tool_name: "research_topic",
              status: "running",
              duration_ms: null,
            }),
            makeCall({
              tool_use_id: "tu-s",
              tool_name: "researcher:search_pubmed",
              tool_input: { query: "achilles" },
              status: "running",
              duration_ms: null,
              agent: "researcher",
              is_subagent: true,
              parent_tool_use_id: "tu-r",
            }),
          ],
        }}
      />,
    );

    expect(screen.getByText("Researcher · Searching PubMed…")).toBeInTheDocument();
  });
});

describe("App integration: process timeline & knowledge pill navigation", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/");
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("streams Coach -> Researcher SSE events and opens Knowledge panel when clicking a Saved Topic KB pill", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/health") {
        return jsonResponse({
          status: "ok",
          model_id: "gemini-test",
          api_key_configured: true,
        });
      }
      if (url === "/api/sessions" && method === "GET") {
        return jsonResponse({
          sessions: [{ session_id: "knee-rehab", message_count: 0, total_tokens: 0, preview: "" }],
        });
      }
      if (url === "/api/commands") {
        return jsonResponse({ commands: [], kb_slugs: [], exercise_slugs: [] });
      }
      if (url === "/api/sessions/knee-rehab/messages") {
        return jsonResponse({ session_id: "knee-rehab", messages: [], usage: null });
      }
      if (url === "/api/sessions/knee-rehab/chat" && method === "POST") {
        return sseResponse([
          'event: tool_start\ndata: {"tool_use_id":"tu-r","tool_name":"research_topic","tool_input":{"topic":"patellar tendinopathy"},"agent":"rehab_agent","is_subagent":false,"parent_tool_use_id":null}\n\n',
          'event: tool_start\ndata: {"tool_use_id":"tu-s1","tool_name":"researcher:search_pubmed","tool_input":{"query":"patellar tendinopathy"},"agent":"researcher","is_subagent":true,"parent_tool_use_id":"tu-r"}\n\n',
          'event: tool_end\ndata: {"tool_use_id":"tu-s1","tool_name":"researcher:search_pubmed","status":"ok","duration_ms":300,"result_preview":"{\\"count\\":2}","agent":"researcher","is_subagent":true,"parent_tool_use_id":"tu-r"}\n\n',
          'event: tool_start\ndata: {"tool_use_id":"tu-s2","tool_name":"researcher:save_topic_kb","tool_input":{"topic":"Patellar Tendinopathy","slug":"patellar-tendinopathy"},"agent":"researcher","is_subagent":true,"parent_tool_use_id":"tu-r"}\n\n',
          'event: tool_end\ndata: {"tool_use_id":"tu-s2","tool_name":"researcher:save_topic_kb","status":"ok","duration_ms":150,"result_preview":"{\\"status\\":\\"saved\\",\\"kb\\":{\\"slug\\":\\"patellar-tendinopathy\\"}}","agent":"researcher","is_subagent":true,"parent_tool_use_id":"tu-r"}\n\n',
          'event: tool_end\ndata: {"tool_use_id":"tu-r","tool_name":"research_topic","status":"ok","duration_ms":600,"result_preview":"{\\"status\\":\\"ok\\"}","agent":"rehab_agent","is_subagent":false,"parent_tool_use_id":null}\n\n',
          'event: text_delta\ndata: {"text":"Updated your patellar evidence."}\n\n',
          'event: done\ndata: {"session_id":"knee-rehab","stop_reason":"end_turn","cancelled":false,"usage":{"totals":{"input_tokens":100,"output_tokens":40,"total_tokens":140,"latest_context_size":100},"turns":[{"input_tokens":100,"output_tokens":40,"context_size":100}]}}\n\n',
        ]);
      }
      if (url === "/api/knowledge/topics") {
        return jsonResponse({
          topics: [
            {
              slug: "patellar-tendinopathy",
              title: "Patellar Tendinopathy",
              evidence_tier: "high",
              revision: 1,
              source_count: 2,
              last_verified_at: "2026-12-17",
              age_days: 0,
              is_stale: false,
              is_low_evidence: false,
              freshness_warning: null,
            },
          ],
        });
      }
      if (url === "/api/knowledge/exercises") {
        return jsonResponse({ exercises: [] });
      }
      if (url === "/api/knowledge/topics/patellar-tendinopathy") {
        return jsonResponse({
          slug: "patellar-tendinopathy",
          title: "Patellar Tendinopathy",
          evidence_tier: "high",
          revision: 1,
          source_count: 2,
          last_verified_at: "2026-12-17",
          age_days: 0,
          is_stale: false,
          is_low_evidence: false,
          freshness_warning: null,
          markdown: "Heavy slow resistance is well supported.",
        });
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("gemini-test")).toBeInTheDocument();
    });

    const textarea = screen.getByLabelText("Chat message");
    fireEvent.change(textarea, { target: { value: "Research patellar tendinopathy" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    const kbPill = await screen.findByRole("button", {
      name: /Saved Topic KB: patellar-tendinopathy/i,
    });
    expect(screen.getByText("2 steps · 450ms")).toBeInTheDocument();
    expect(document.querySelector(".tool-subagent-group")).toHaveAttribute(
      "data-parent-tool-use-id",
      "tu-r",
    );

    // Click the outcome pill -> opens Knowledge panel and renders the Topic KB detail.
    fireEvent.click(kbPill);
    await waitFor(() => {
      expect(screen.getByText("Heavy slow resistance is well supported.")).toBeInTheDocument();
    });
  });

  it("extracts clickable My Rehab target for save_rehab_plan and exercise targets for prepare_exercise_cards", () => {
    const outcomes = extractToolOutcomes([
      makeCall({
        tool_use_id: "tu-cur",
        tool_name: "prepare_exercise_cards",
        result_preview: JSON.stringify({
          status: "ok",
          cards: [
            { slug: "wall-sit-isometric", name: "Wall Sit Isometric" },
            { slug: "spanish-squat-isometric", name: "Spanish Squat Isometric" },
          ],
        }),
      }),
      makeCall({
        tool_use_id: "tu-plan",
        tool_name: "save_rehab_plan",
        tool_input: { condition_id: 2, title: "Knee Plan" },
      }),
    ]);

    expect(outcomes).toEqual([
      {
        key: "exercise:wall-sit-isometric",
        label: "Saved Exercise: wall-sit-isometric",
        toolName: "prepare_exercise_cards",
        target: { kind: "exercise", slug: "wall-sit-isometric" },
      },
      {
        key: "exercise:spanish-squat-isometric",
        label: "Saved Exercise: spanish-squat-isometric",
        toolName: "prepare_exercise_cards",
        target: { kind: "exercise", slug: "spanish-squat-isometric" },
      },
      {
        key: "save_rehab_plan:2",
        label: "Saved Rehab Plan",
        toolName: "save_rehab_plan",
        target: { kind: "rehab", conditionId: 2 },
      },
    ]);
  });
});
