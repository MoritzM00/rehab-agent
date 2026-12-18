import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App.tsx";
import { jsonResponse } from "./testHelpers.ts";

function mockBaseEndpoints(extra?: (url: string) => Response | null) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : input.toString();

    if (extra) {
      const custom = extra(url);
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
            last_verified_at: "2026-06-01",
            age_days: 10,
            is_stale: false,
            is_low_evidence: false,
            freshness_warning: null,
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
        last_verified_at: "2026-06-01",
        age_days: 200,
        is_stale: true,
        is_low_evidence: false,
        freshness_warning: "STALE: last verified 200 days ago.",
        markdown:
          "# Rotator Cuff Tendinopathy\n\nProgressive **loading** reduces pain.\n\n- Keep elbow pinned",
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
        markdown: "### Side-Lying External Rotation\n\n**Execution Cues**\n- Pin elbow with towel",
      });
    }
    if (url.startsWith("/api/knowledge/search?")) {
      return jsonResponse({
        query: "rotator",
        scope: "all",
        hits: [
          {
            entity_type: "topic",
            id: "rotator-cuff",
            title: "Rotator Cuff Tendinopathy",
            snippet: "Progressive rotator cuff loading...",
            badges: ["fresh", "clinical_practice_guideline"],
            url: null,
          },
          {
            entity_type: "video",
            id: "e3Vid000001",
            title: "Shoulder Rehab Guide",
            snippet: "Evidence-based shoulder rehab...",
            badges: ["E3 Rehab", "trusted"],
            url: "https://www.youtube.com/watch?v=e3Vid000001",
          },
          {
            entity_type: "paper",
            id: "pmid:32456789",
            title: "Rotator Cuff Guideline",
            snippet: "Systematic review...",
            badges: ["PMID:32456789", "2020"],
            url: "javascript:alert(1)",
          },
        ],
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });
}

describe("KnowledgePanel", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/");
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("opens from the topbar, persists open state, browses lists, and renders Markdown details", async () => {
    mockBaseEndpoints();
    const { unmount } = render(<App />);

    expect(screen.queryByRole("complementary", { name: "Local knowledge base" })).toBeNull();

    const toggle = screen.getByRole("button", { name: /knowledge/i });
    fireEvent.click(toggle);

    await waitFor(() => {
      expect(screen.getByText("Rotator Cuff Tendinopathy")).toBeInTheDocument();
      expect(screen.getByText("Side-Lying External Rotation")).toBeInTheDocument();
    });
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-open")).toBe("1");

    // Scope chip filters browse view.
    fireEvent.click(screen.getByRole("button", { name: "Exercises" }));
    expect(screen.queryByText("Rotator Cuff Tendinopathy")).toBeNull();
    expect(screen.getByText("Side-Lying External Rotation")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Videos" }));
    expect(screen.getByText("Type to search cached videos.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "All" }));

    // Clicking a topic renders Markdown + freshness warning.
    fireEvent.click(screen.getByText("Rotator Cuff Tendinopathy"));
    await waitFor(() => {
      expect(screen.getByText("STALE: last verified 200 days ago.")).toBeInTheDocument();
      expect(screen.getByText("loading")).toBeInTheDocument();
      expect(screen.getByText("Keep elbow pinned")).toBeInTheDocument();
    });

    // Escape goes back to the browse list.
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => {
      expect(screen.getByLabelText("Search local knowledge")).toBeInTheDocument();
    });

    // Clicking an exercise card renders its Markdown.
    fireEvent.click(screen.getByText("Side-Lying External Rotation"));
    await waitFor(() => {
      expect(screen.getByText("Pin elbow with towel")).toBeInTheDocument();
    });

    // Remounting keeps the panel open.
    unmount();
    render(<App />);
    await waitFor(() => {
      expect(
        screen.getByRole("complementary", { name: "Local knowledge base" }),
      ).toBeInTheDocument();
    });
  });

  it("searches with debounce, opens safe external links, and blocks unsafe URLs", async () => {
    mockBaseEndpoints();
    render(<App />);

    // Cmd/Ctrl+K opens the panel and focuses search.
    fireEvent.keyDown(document, { key: "k", ctrlKey: true });

    const searchInput = await screen.findByLabelText("Search local knowledge");
    fireEvent.change(searchInput, { target: { value: "rotator" } });

    await waitFor(() => {
      expect(screen.getByText("Shoulder Rehab Guide")).toBeInTheDocument();
      expect(screen.getByText("Rotator Cuff Guideline")).toBeInTheDocument();
    });

    const videoLink = screen.getByText("Shoulder Rehab Guide").closest("a");
    expect(videoLink).not.toBeNull();
    expect(videoLink?.getAttribute("href")).toBe("https://www.youtube.com/watch?v=e3Vid000001");
    expect(videoLink?.getAttribute("target")).toBe("_blank");
    expect(videoLink?.getAttribute("rel")).toBe("noopener noreferrer");

    // Unsafe javascript: URL is not rendered as an anchor.
    const unsafePaper = screen.getByText("Rotator Cuff Guideline").closest("a");
    expect(unsafePaper).toBeNull();

    // Clicking a topic search hit opens its Markdown detail.
    fireEvent.click(screen.getByText("Rotator Cuff Tendinopathy"));
    await waitFor(() => {
      expect(screen.getByText("Keep elbow pinned")).toBeInTheDocument();
    });
  });

  it("shows an error status when search fails", async () => {
    mockBaseEndpoints((url) =>
      url.startsWith("/api/knowledge/search?")
        ? jsonResponse({ detail: "Search query must contain at least one alphanumeric term." }, 400)
        : null,
    );
    render(<App />);

    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));
    const searchInput = await screen.findByLabelText("Search local knowledge");
    fireEvent.change(searchInput, { target: { value: "---" } });

    await waitFor(() => {
      expect(
        screen.getByText("Search query must contain at least one alphanumeric term."),
      ).toBeInTheDocument();
    });
  });

  it("resizes via pointer drag, clamps to bounds, persists width, and resets on double-click", async () => {
    mockBaseEndpoints();
    Object.defineProperty(window, "innerWidth", {
      value: 1200,
      configurable: true,
      writable: true,
    });

    const firePointer = (
      target: Element | Window,
      type: "pointerdown" | "pointermove" | "pointerup",
      clientX = 0,
      button = 0,
    ) => {
      fireEvent(target, new MouseEvent(type, { bubbles: true, cancelable: true, clientX, button }));
    };

    const { unmount } = render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));

    const panel = await screen.findByRole("complementary", { name: "Local knowledge base" });
    const handle = screen.getByRole("separator", { name: "Resize knowledge panel" });

    // Default width uses CSS responsive fallback (no inline custom property yet).
    expect(panel.style.getPropertyValue("--kp-width")).toBe("");
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBeNull();

    // Non-primary clicks (e.g. right-click) do not start a drag.
    firePointer(handle, "pointerdown", 800, 2);
    expect(document.body.classList.contains("kp-resizing")).toBe(false);

    // Clicking without moving does not persist a fixed pixel width.
    firePointer(handle, "pointerdown", 800);
    firePointer(window, "pointerup", 800);
    expect(panel.style.getPropertyValue("--kp-width")).toBe("");
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBeNull();

    // Drag left by 120px widens the panel from default 384px (32% of 1200px) to 504px.
    firePointer(handle, "pointerdown", 800);
    expect(document.body.classList.contains("kp-resizing")).toBe(true);
    firePointer(window, "pointermove", 680);
    expect(panel.style.getPropertyValue("--kp-width")).toBe("504px");
    firePointer(window, "pointerup", 680);

    expect(document.body.classList.contains("kp-resizing")).toBe(false);
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBe("504");

    // Dragging far left clamps to viewportWidth - 360 = 840px.
    firePointer(handle, "pointerdown", 700);
    firePointer(window, "pointermove", 0);
    expect(panel.style.getPropertyValue("--kp-width")).toBe("840px");
    firePointer(window, "pointerup", 0);
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBe("840");

    // Dragging far right clamps to MIN_PANEL_WIDTH = 300px.
    firePointer(handle, "pointerdown", 300);
    firePointer(window, "pointermove", 1100);
    expect(panel.style.getPropertyValue("--kp-width")).toBe("300px");
    firePointer(window, "pointerup", 1100);
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBe("300");

    // Remounting restores persisted width.
    unmount();
    render(<App />);
    const restoredPanel = await screen.findByRole("complementary", {
      name: "Local knowledge base",
    });
    expect(restoredPanel.style.getPropertyValue("--kp-width")).toBe("300px");

    // Double-clicking resets back to default responsive CSS width.
    const restoredHandle = screen.getByRole("separator", { name: "Resize knowledge panel" });
    fireEvent.doubleClick(restoredHandle);
    expect(restoredPanel.style.getPropertyValue("--kp-width")).toBe("");
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBeNull();
  });

  it("supports keyboard resizing and ignores invalid stored widths", async () => {
    mockBaseEndpoints();
    Object.defineProperty(window, "innerWidth", {
      value: 1200,
      configurable: true,
      writable: true,
    });
    window.localStorage.setItem("rehab-agent-knowledge-panel-width", "not-a-number");

    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));

    const panel = await screen.findByRole("complementary", { name: "Local knowledge base" });
    const handle = screen.getByRole("separator", { name: "Resize knowledge panel" });

    expect(panel.style.getPropertyValue("--kp-width")).toBe("");

    // ArrowLeft widens from default 384px by 24px -> 408px.
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(panel.style.getPropertyValue("--kp-width")).toBe("408px");
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBe("408");

    // Shift+ArrowLeft widens by 64px -> 472px.
    fireEvent.keyDown(handle, { key: "ArrowLeft", shiftKey: true });
    expect(panel.style.getPropertyValue("--kp-width")).toBe("472px");

    // ArrowRight narrows by 24px -> 448px.
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(panel.style.getPropertyValue("--kp-width")).toBe("448px");

    // Home resets to default width.
    fireEvent.keyDown(handle, { key: "Home" });
    expect(panel.style.getPropertyValue("--kp-width")).toBe("");
    expect(window.localStorage.getItem("rehab-agent-knowledge-panel-width")).toBeNull();
  });

  it("groups exercise cards by body area by default and filters via body-area chips", async () => {
    mockBaseEndpoints((url) => {
      if (url === "/api/knowledge/exercises") {
        return jsonResponse({
          exercises: [
            {
              slug: "spanish-squat",
              title: "Spanish Squat Isometric",
              body_area: "knee",
              equipment: "Heavy band",
              revision: 1,
              demo_video_count: 1,
              paper_count: 2,
            },
            {
              slug: "wall-sit",
              title: "Wall Sit Isometric",
              body_area: "knee",
              equipment: "Wall",
              revision: 1,
              demo_video_count: 1,
              paper_count: 1,
            },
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
      return null;
    });

    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /knowledge/i }));

    // Wait for exercise cards and body-area filter chips to appear.
    const kneeFilter = await screen.findByRole("button", { name: "Knee (2)" });
    const shoulderFilter = screen.getByRole("button", { name: "Shoulder (1)" });
    expect(screen.getByRole("button", { name: "All (3)" })).toHaveAttribute("aria-pressed", "true");

    // Grouped visually by default (Knee + Shoulder headings present, all 3 cards shown).
    expect(screen.getByRole("heading", { name: /Knee/i })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /Shoulder/i })).toBeInTheDocument();
    expect(screen.getByText("Spanish Squat Isometric")).toBeInTheDocument();
    expect(screen.getByText("Side-Lying External Rotation")).toBeInTheDocument();

    // Filter to Knee -> hides Shoulder exercise.
    fireEvent.click(kneeFilter);
    expect(kneeFilter).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Spanish Squat Isometric")).toBeInTheDocument();
    expect(screen.getByText("Wall Sit Isometric")).toBeInTheDocument();
    expect(screen.queryByText("Side-Lying External Rotation")).not.toBeInTheDocument();

    // Filter to Shoulder -> shows only Shoulder exercise.
    fireEvent.click(shoulderFilter);
    expect(screen.getByText("Side-Lying External Rotation")).toBeInTheDocument();
    expect(screen.queryByText("Spanish Squat Isometric")).not.toBeInTheDocument();
  });
});
