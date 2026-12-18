import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App.tsx";
import { PainTrendChart } from "../components/rehab/PainTrendChart.tsx";
import type { CheckinRecord } from "../types/rehab.ts";
import {
  CONDITION_1_V1,
  CONDITION_1_V2,
  CONDITION_2_DETAIL,
  jsonResponse,
  OVERVIEW_CONDITIONS,
  sseResponse,
} from "./rehabFixtures.ts";

function mockAppEndpoints(extra?: (url: string, method: string) => Response | null) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";

    if (extra) {
      const custom = extra(url, method);
      if (custom) return custom;
    }

    if (url === "/api/health") {
      return jsonResponse({ status: "ok", model_id: "gemini-test", api_key_configured: true });
    }
    if (url === "/api/sessions") {
      return jsonResponse({
        sessions: [{ session_id: "s1", message_count: 0, total_tokens: 0, preview: "" }],
      });
    }
    if (url === "/api/commands") {
      return jsonResponse({ commands: [], kb_slugs: ["rotator-cuff"], exercise_slugs: ["er"] });
    }
    if (url === "/api/sessions/s1/messages") {
      return jsonResponse({ session_id: "s1", messages: [], usage: null });
    }
    if (url === "/api/knowledge/topics") {
      return jsonResponse({
        topics: [
          {
            slug: "rotator-cuff",
            title: "Rotator Cuff Tendinopathy",
            evidence_tier: "clinical_practice_guideline",
            revision: 2,
            source_count: 3,
            last_verified_at: "2025-11-01",
            age_days: 200,
            is_stale: true,
            is_low_evidence: false,
            freshness_warning: "STALE: last verified 200 days ago.",
          },
        ],
      });
    }
    if (url === "/api/knowledge/exercises") {
      return jsonResponse({
        exercises: [
          {
            slug: "side-lying-er",
            title: "Side-Lying External Rotation",
            body_area: "shoulder",
            equipment: "Light dumbbell",
            revision: 1,
            demo_video_count: 1,
            paper_count: 1,
          },
        ],
      });
    }
    if (url === "/api/knowledge/topics/rotator-cuff") {
      return jsonResponse({
        slug: "rotator-cuff",
        title: "Rotator Cuff Tendinopathy",
        evidence_tier: "clinical_practice_guideline",
        revision: 2,
        source_count: 3,
        last_verified_at: "2025-11-01",
        age_days: 200,
        is_stale: true,
        is_low_evidence: false,
        freshness_warning: "STALE: last verified 200 days ago.",
        markdown: "# Rotator Cuff Tendinopathy\n\nProgressive loading helps.",
      });
    }
    if (url === "/api/knowledge/exercises/side-lying-er") {
      return jsonResponse({
        slug: "side-lying-er",
        title: "Side-Lying External Rotation",
        body_area: "shoulder",
        equipment: "Light dumbbell",
        revision: 1,
        demo_video_count: 1,
        paper_count: 1,
        markdown: "### Side-Lying External Rotation\n\nPin elbow with towel.",
      });
    }
    if (url === "/api/rehab/overview") {
      return jsonResponse({ conditions: OVERVIEW_CONDITIONS });
    }
    if (url === "/api/rehab/conditions/1") {
      return jsonResponse(CONDITION_1_V2);
    }
    if (url === "/api/rehab/conditions/1?plan_version=1") {
      return jsonResponse(CONDITION_1_V1);
    }
    if (url === "/api/rehab/conditions/2") {
      return jsonResponse(CONDITION_2_DETAIL);
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });
}

describe("My Rehab side panel", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/");
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("switches between Knowledge and My Rehab tabs, persists tab choice, and Cmd/Ctrl+K jumps back to Knowledge search", async () => {
    mockAppEndpoints();
    const { unmount } = render(<App />);

    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));
    await screen.findByLabelText("Search local knowledge");

    // Switch to My Rehab tab.
    fireEvent.click(screen.getByRole("tab", { name: "My Rehab" }));
    await waitFor(() => {
      expect(
        screen.getByText("Avoid deep loaded squats past 90 degrees until cleared."),
      ).toBeInTheDocument();
    });
    expect(window.localStorage.getItem("rehab-agent-panel-tab")).toBe("rehab");

    // Remounting preserves the My Rehab tab.
    unmount();
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "My Rehab" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    // Cmd/Ctrl+K always switches to Knowledge and focuses search.
    fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    const searchInput = await screen.findByLabelText("Search local knowledge");
    expect(searchInput).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Knowledge" })).toHaveAttribute("aria-selected", "true");
  });

  it("shows empty state when no conditions exist and prefills composer on 1-click button without auto-sending", async () => {
    const fetchSpy = mockAppEndpoints((url) =>
      url === "/api/rehab/overview" ? jsonResponse({ conditions: [] }) : null,
    );
    render(<App />);

    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));
    fireEvent.click(screen.getByRole("tab", { name: "My Rehab" }));

    const cta = await screen.findByRole("button", { name: "Share diagnosis with Coach" });
    expect(screen.getByText("No saved rehab profile yet")).toBeInTheDocument();

    fireEvent.click(cta);
    const composer = screen.getByLabelText("Chat message") as HTMLTextAreaElement;
    expect(composer.value).toContain("diagnosis");
    // Must never auto-send a chat request.
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes("/chat"))).toBe(false);
  });

  it("renders precautions banner, switches conditions, toggles 2-pillar plan + version, and prefills quick prompts", async () => {
    mockAppEndpoints();
    render(<App />);

    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));
    fireEvent.click(screen.getByRole("tab", { name: "My Rehab" }));

    // Precautions banner + plan v2 ("The Why" default).
    await waitFor(() => {
      expect(screen.getByRole("region", { name: "Doctor precautions" })).toHaveTextContent(
        "Avoid deep loaded squats past 90 degrees until cleared.",
      );
      expect(screen.getByText("tendon adaptation")).toBeInTheDocument();
    });

    // Verified source links: safe paper/video rendered as <a>, unsafe javascript: blocked.
    const paperLink = screen.getByText(/Patellar Tendinopathy Guideline/).closest("a");
    expect(paperLink?.getAttribute("href")).toBe("https://pubmed.ncbi.nlm.nih.gov/32456789/");
    expect(paperLink?.getAttribute("rel")).toBe("noopener noreferrer");
    expect(screen.getByText(/Unsafe Link Paper/).closest("a")).toBeNull();

    const videoLink = screen.getByText(/Patellar Tendon Loading Demo/).closest("a");
    expect(videoLink?.getAttribute("href")).toBe("https://www.youtube.com/watch?v=e3Vid000001");

    // Toggle to "The Exercises" pillar.
    fireEvent.click(screen.getByRole("tab", { name: "The Exercises" }));
    const planBody = screen.getByRole("tabpanel");
    expect(within(planBody).getByText("Tempo leg press 4x8")).toBeInTheDocument();
    expect(within(planBody).getByText("Isometric wall sit holds")).toBeInTheDocument();

    // Switch plan version to v1 (preserves active pillar tab).
    const versionSelect = screen.getByLabelText("Plan version");
    fireEvent.change(versionSelect, { target: { value: "1" } });
    await waitFor(() => {
      expect(screen.getByText("Phase 1: Isometric Analgesia")).toBeInTheDocument();
      expect(screen.getByText("Spanish squat holds 5x45s")).toBeInTheDocument();
    });

    // Switching back to the latest version (v2) returns to follow-latest without ?plan_version=2.
    fireEvent.change(screen.getByLabelText("Plan version"), { target: { value: "2" } });
    await waitFor(() => {
      expect(screen.getByText("Phase 2: Heavy Slow Resistance")).toBeInTheDocument();
      expect(
        within(screen.getByRole("tabpanel")).getByText("Tempo leg press 4x8"),
      ).toBeInTheDocument();
    });

    // Quick-prompt buttons prefill composer.
    const composer = screen.getByLabelText("Chat message") as HTMLTextAreaElement;
    fireEvent.click(screen.getByRole("button", { name: "Log check-in" }));
    expect(composer.value).toContain("Patellar Tendinopathy");
    expect(composer.value).toContain("Pain during session");

    fireEvent.click(screen.getByRole("button", { name: "Review progress" }));
    expect(composer.value).toContain("review my recent check-ins");

    // Switch to second condition (no precautions, no plan, 0 check-ins).
    fireEvent.click(screen.getByRole("button", { name: /Rotator Cuff Tendinopathy/i }));
    await waitFor(() => {
      expect(screen.getByText("No check-ins logged yet.")).toBeInTheDocument();
      expect(screen.getByText("No rehab plan saved yet for this condition.")).toBeInTheDocument();
    });
    expect(screen.queryByRole("region", { name: "Doctor precautions" })).toBeNull();
  });

  it("handles 0, 1, and multiple check-ins cleanly in PainTrendChart without NaN SVG coordinates", () => {
    // 0 check-ins
    const { rerender, container } = render(<PainTrendChart checkins={[]} />);
    expect(screen.getByText("No check-ins logged yet.")).toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();

    // 1 check-in (must not produce NaN anywhere in SVG attributes)
    const singleCheckin: CheckinRecord[] = [
      {
        id: 1,
        condition_id: 1,
        pain_during: 3,
        pain_24h: 2,
        completed_summary: "Wall sit 5x45s",
        aggravating_factors: "None",
        notes: "",
        created_at: "2026-06-10T08:00:00Z",
      },
    ];
    rerender(<PainTrendChart checkins={singleCheckin} />);
    const singleSvg = container.querySelector("svg");
    expect(singleSvg).not.toBeNull();
    expect(singleSvg?.innerHTML).not.toContain("NaN");
    expect(singleSvg?.querySelectorAll("circle").length).toBe(1);
    expect(singleSvg?.querySelectorAll("polygon").length).toBe(1);

    // Multiple check-ins + interactive selection
    rerender(<PainTrendChart checkins={CONDITION_1_V2.recent_checkins} />);
    const multiSvg = container.querySelector("svg");
    expect(multiSvg?.innerHTML).not.toContain("NaN");
    expect(multiSvg?.querySelectorAll("path").length).toBe(2);
    expect(screen.getByText("3/10 acceptable load")).toBeInTheDocument();

    // Defaults to newest check-in readout
    expect(screen.getByText("None today")).toBeInTheDocument();

    // Clicking earlier check-in row updates readout
    fireEvent.click(screen.getByRole("button", { name: /Spanish squat 5x45s/i }));
    expect(screen.getByText("Stairs next morning")).toBeInTheDocument();

    // High-density check-ins (30 points): hit targets must not overlap adjacent points
    const denseCheckins: CheckinRecord[] = Array.from({ length: 30 }, (_, idx) => ({
      id: idx + 100,
      condition_id: 1,
      pain_during: idx % 5,
      pain_24h: (idx + 1) % 5,
      completed_summary: `Session ${idx + 1}`,
      aggravating_factors: "",
      notes: "",
      created_at: `2026-06-${String(30 - idx).padStart(2, "0")}T08:00:00Z`,
    }));
    rerender(<PainTrendChart checkins={denseCheckins} />);
    const hitRects = Array.from(
      container.querySelectorAll<SVGRectElement>(".rehab-chart-point-group rect"),
    );
    expect(hitRects).toHaveLength(30);
    const firstWidth = Number(hitRects[0]?.getAttribute("width"));
    expect(firstWidth).toBeLessThanOrEqual(316 / 29 + 0.01);
  });

  it("renders contextual Ask Coach and Refresh stale topic actions in KnowledgeDetailView", async () => {
    mockAppEndpoints();
    render(<App />);

    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));
    await screen.findByText("Rotator Cuff Tendinopathy");

    // Stale topic shows both Ask Coach and Refresh stale topic.
    fireEvent.click(screen.getByText("Rotator Cuff Tendinopathy"));
    const askBtn = await screen.findByRole("button", { name: "Ask Coach about this" });
    const refreshBtn = screen.getByRole("button", { name: "Refresh stale topic" });

    const composer = screen.getByLabelText("Chat message") as HTMLTextAreaElement;
    fireEvent.click(askBtn);
    expect(composer.value).toContain("Rotator Cuff Tendinopathy");

    fireEvent.click(refreshBtn);
    expect(composer.value).toContain("refresh the stale knowledge base topic");
    expect(composer.value).toContain("rotator-cuff");

    // Exercise card shows Ask Coach about this, but NOT Refresh stale topic.
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.click(await screen.findByText("Side-Lying External Rotation"));
    await screen.findByRole("button", { name: "Ask Coach about this" });
    expect(screen.queryByRole("button", { name: "Refresh stale topic" })).toBeNull();
  });

  it("auto-refreshes My Rehab data when a streamed agent turn finishes", async () => {
    let overviewCalls = 0;
    mockAppEndpoints((url, method) => {
      if (url === "/api/rehab/overview") {
        overviewCalls += 1;
        return jsonResponse({ conditions: OVERVIEW_CONDITIONS });
      }
      if (url === "/api/sessions/s1/chat" && method === "POST") {
        return sseResponse([
          'event: text_delta\ndata: {"text":"Logged your check-in."}\n\n',
          'event: done\ndata: {"session_id":"s1","stop_reason":"end_turn","cancelled":false,"usage":{"totals":{"input_tokens":50,"output_tokens":20,"total_tokens":70,"latest_context_size":50},"turns":[{"input_tokens":50,"output_tokens":20,"context_size":50}]}}\n\n',
        ]);
      }
      return null;
    });

    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));
    fireEvent.click(screen.getByRole("tab", { name: "My Rehab" }));

    await waitFor(() => {
      expect(overviewCalls).toBe(1);
      expect(screen.getByText("None today")).toBeInTheDocument();
    });

    // Select an earlier check-in before triggering a chat turn.
    fireEvent.click(screen.getByRole("button", { name: /Spanish squat 5x45s/i }));
    expect(screen.getByText("Stairs next morning")).toBeInTheDocument();

    const composer = screen.getByLabelText("Chat message");
    fireEvent.change(composer, { target: { value: "Logged 2/10 pain today." } });
    fireEvent.keyDown(composer, { key: "Enter" });

    await waitFor(() => {
      expect(screen.getByText("Logged your check-in.")).toBeInTheDocument();
      expect(overviewCalls).toBeGreaterThanOrEqual(2);
    });
    // Background refresh keeps ConditionContent mounted and preserves selected check-in.
    expect(screen.getByText("Stairs next morning")).toBeInTheDocument();
  });
});
