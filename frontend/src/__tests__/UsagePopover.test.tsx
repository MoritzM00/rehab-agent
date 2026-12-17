import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Topbar } from "../components/Topbar.tsx";
import { UsagePopover } from "../components/UsagePopover.tsx";
import type { UsageSummary } from "../types/api.ts";

function renderTopbar(usage: UsageSummary | null) {
  return render(
    <div>
      <Topbar
        sessionId="knee-rehab"
        sessions={[
          {
            session_id: "knee-rehab",
            message_count: 4,
            total_tokens: usage?.totals?.total_tokens ?? 0,
            preview: "Isometric progression",
          },
        ]}
        activeMessageCount={4}
        modelId="gemini-test-model"
        usage={usage}
        streaming={false}
        theme="light"
        knowledgeOpen={false}
        onToggleKnowledge={vi.fn()}
        onToggleTheme={vi.fn()}
        onSelectSession={vi.fn()}
        onCreateSession={vi.fn().mockResolvedValue(undefined)}
        onRefreshSessions={vi.fn()}
      />
      <button type="button" data-testid="outside-target">
        Outside
      </button>
    </div>,
  );
}

const RICH_USAGE: UsageSummary = {
  totals: {
    turn_count: 3,
    input_tokens: 18_000,
    output_tokens: 2_000,
    total_tokens: 20_000,
    subagent_tokens: 5_000,
    cache_read_tokens: 9_000,
    cache_write_tokens: 1_200,
    latest_context_size: 24_500,
  },
  turns: [
    {
      turn: 1,
      timestamp: "2026-12-17T10:00:00.000Z",
      cycles: 2,
      input_tokens: 4_000,
      output_tokens: 500,
      total_tokens: 4_500,
      cache_read_tokens: 0,
      context_size: 4_000,
    },
    {
      turn: 2,
      timestamp: "2026-12-17T10:02:00.000Z",
      cycles: 3,
      input_tokens: 6_000,
      output_tokens: 700,
      total_tokens: 6_700,
      cache_read_tokens: 3_000,
      context_size: 12_200,
    },
    {
      turn: 3,
      timestamp: "2026-12-17T10:05:00.000Z",
      cycles: 1,
      input_tokens: 8_000,
      output_tokens: 800,
      total_tokens: 8_800,
      cache_read_tokens: 6_000,
      context_size: 24_500,
    },
  ],
};

describe("UsagePopover and Topbar trigger", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("hides the usage pill trigger when no usage data is available", () => {
    renderTopbar(null);
    const pill = document.getElementById("usage-pill");
    expect(pill).not.toBeNull();
    expect(pill).toHaveAttribute("hidden");
  });

  it("opens on trigger click, closes on Escape restoring focus, and closes on outside click", () => {
    renderTopbar(RICH_USAGE);

    const trigger = document.getElementById("usage-pill") as HTMLButtonElement;
    const popover = document.getElementById("usage-popover") as HTMLDivElement;

    expect(trigger.tagName).toBe("BUTTON");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveAttribute("aria-controls", "usage-popover");
    expect(popover).toHaveAttribute("hidden");

    // Open via click
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(popover).not.toHaveAttribute("hidden");

    // Clicking inside the popover keeps it open
    fireEvent.click(popover);
    expect(popover).not.toHaveAttribute("hidden");

    // Pressing Escape closes the popover and restores focus to trigger
    fireEvent.keyDown(document, { key: "Escape" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(popover).toHaveAttribute("hidden");
    expect(document.activeElement).toBe(trigger);

    // Reopen and close via outside click
    fireEvent.click(trigger);
    expect(popover).not.toHaveAttribute("hidden");
    fireEvent.click(screen.getByTestId("outside-target"));
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(popover).toHaveAttribute("hidden");
  });

  it("closes the session popover when opening the usage popover and vice versa", () => {
    renderTopbar(RICH_USAGE);

    const sessionBtn = document.getElementById("session-menu-btn") as HTMLButtonElement;
    const sessionPopover = document.getElementById("session-popover") as HTMLDivElement;
    const usageBtn = document.getElementById("usage-pill") as HTMLButtonElement;
    const usagePopover = document.getElementById("usage-popover") as HTMLDivElement;

    fireEvent.click(sessionBtn);
    expect(sessionPopover).not.toHaveAttribute("hidden");
    expect(usagePopover).toHaveAttribute("hidden");

    fireEvent.click(usageBtn);
    expect(usagePopover).not.toHaveAttribute("hidden");
    expect(sessionPopover).toHaveAttribute("hidden");

    fireEvent.click(sessionBtn);
    expect(sessionPopover).not.toHaveAttribute("hidden");
    expect(usagePopover).toHaveAttribute("hidden");
  });

  it("renders summary cards, prompt cache percentage, Coach vs Researcher split, sparkline, and turn table", () => {
    render(<UsagePopover open={true} usage={RICH_USAGE} onClose={vi.fn()} />);

    const dialog = screen.getByRole("dialog", { name: /Usage and context inspector/i });
    expect(dialog).toBeVisible();

    // Summary metric cards
    expect(within(dialog).getByText("20,000")).toBeInTheDocument();
    expect(within(dialog).getByText("18,000 in · 2,000 out")).toBeInTheDocument();
    expect(within(dialog).getByText("6 cycles")).toBeInTheDocument();
    expect(within(dialog).getByText("9,000")).toBeInTheDocument();
    expect(within(dialog).getByText("50% of input")).toBeInTheDocument();

    // Coach vs. Researcher split bar (15,000 coach = 75%, 5,000 researcher = 25%)
    const splitBar = within(dialog).getByRole("img", {
      name: /Coach 15,000 tokens \(75%\), Researcher 5,000 tokens \(25%\)/i,
    });
    expect(splitBar).toBeInTheDocument();
    expect(within(dialog).getByText("15,000 (75%)")).toBeInTheDocument();
    expect(within(dialog).getByText("5,000 (25%)")).toBeInTheDocument();

    // Context growth sparkline SVG with accessible label and per-bar <title> tooltips
    const sparkline = within(dialog).getByRole("img", {
      name: /Context size across 3 turns, from 4,000 to 24,500 tokens \(peak 24,500\)/i,
    });
    expect(sparkline.tagName.toLowerCase()).toBe("svg");
    const rects = Array.from(sparkline.querySelectorAll("rect"));
    expect(rects).toHaveLength(3);
    expect(rects.map((rect) => rect.querySelector("title")?.textContent)).toEqual([
      "Turn #1: 4,000 context tokens",
      "Turn #2: 12,200 context tokens",
      "Turn #3: 24,500 context tokens",
    ]);

    // No large-context tip below 60,000
    expect(within(dialog).queryByRole("note")).not.toBeInTheDocument();

    // Per-turn breakdown table with Cycles column
    const table = within(dialog).getByRole("table");
    expect(within(table).getByText("Cycles")).toBeInTheDocument();
    expect(within(table).getByText("#1")).toBeInTheDocument();
    expect(within(table).getByText("#2")).toBeInTheDocument();
    expect(within(table).getByText("#3")).toBeInTheDocument();
    expect(within(table).getByText("4,000 / 500")).toBeInTheDocument();
    expect(within(table).getByText("8,000 / 800")).toBeInTheDocument();
  });

  it("displays the large-context tip when latest_context_size is at least 60,000", () => {
    const largeUsage: UsageSummary = {
      totals: {
        turn_count: 1,
        input_tokens: 62_000,
        output_tokens: 1_500,
        total_tokens: 63_500,
        latest_context_size: 62_000,
      },
      turns: [
        {
          turn: 1,
          input_tokens: 62_000,
          output_tokens: 1_500,
          context_size: 62_000,
        },
      ],
    };

    render(<UsagePopover open={true} usage={largeUsage} onClose={vi.fn()} />);

    expect(screen.getByRole("note")).toHaveTextContent("Tip: run /new to reset context size.");
    // Only 1 turn -> sparkline should not render
    expect(screen.queryByRole("img", { name: /Context size across/i })).not.toBeInTheDocument();
    // No subagent tokens -> split bar should not render
    expect(screen.queryByRole("img", { name: /Coach/i })).not.toBeInTheDocument();
    // No cycles -> Cycles column omitted
    expect(screen.queryByText("Cycles")).not.toBeInTheDocument();
    // Prompt cache 0 -> shows em-dash
    expect(screen.getByText("no cache hits")).toBeInTheDocument();
  });

  it("handles empty or minimal usage gracefully", () => {
    const onClose = vi.fn();
    render(<UsagePopover open={true} usage={null} onClose={onClose} />);

    expect(screen.getByText("No turns recorded yet.")).toBeInTheDocument();
    expect(screen.getByText("0 in · 0 out")).toBeInTheDocument();
    expect(screen.getByText("no cache hits")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close usage inspector" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
