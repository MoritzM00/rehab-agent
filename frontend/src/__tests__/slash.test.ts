import { describe, expect, it } from "vitest";
import { computeSlashMatches, isExactSlashMatch, type SlashMatchContext } from "../lib/slash.ts";

const ctx: SlashMatchContext = {
  commands: [
    { name: "/help", arg_hint: "", description: "Show available commands" },
    { name: "/kb", arg_hint: "[slug]", description: "Browse Topic Knowledge Base" },
    { name: "/exercises", arg_hint: "[slug]", description: "Browse Exercise Cards" },
    { name: "/resume", arg_hint: "<session_id>", description: "Switch to a saved session" },
    { name: "/channels", arg_hint: "[list|add|remove]", description: "Manage trusted channels" },
  ],
  kbSlugs: ["patellar-tendinopathy", "rotator-cuff"],
  exerciseSlugs: ["spanish-squat", "calf-raise"],
  sessions: [
    { session_id: "knee-rehab", message_count: 4, total_tokens: 500, preview: "Knee check-in" },
  ],
};

describe("computeSlashMatches", () => {
  it("matches top-level slash commands and sets autoSubmit based on arg_hint", () => {
    const matches = computeSlashMatches("/h", ctx);
    expect(matches).toEqual([
      {
        label: "/help",
        argHint: "",
        description: "Show available commands",
        insertText: "/help",
        autoSubmit: true,
      },
    ]);

    const kbMatch = computeSlashMatches("/kb", ctx);
    expect(kbMatch[0]?.insertText).toBe("/kb ");
    expect(kbMatch[0]?.autoSubmit).toBe(false);
  });

  it("autocompletes /kb, /exercises, /resume, and /channels subcommands", () => {
    expect(computeSlashMatches("/kb pat", ctx).map((m) => m.insertText)).toEqual([
      "/kb patellar-tendinopathy",
    ]);
    expect(computeSlashMatches("/exercises sq", ctx).map((m) => m.insertText)).toEqual([
      "/exercises spanish-squat",
    ]);
    expect(computeSlashMatches("/resume knee", ctx).map((m) => m.insertText)).toEqual([
      "/resume knee-rehab",
    ]);
    expect(computeSlashMatches("/channels a", ctx)).toEqual([
      {
        label: "/channels add",
        argHint: "<name> [@handle]",
        description: "Add or update a trusted channel",
        insertText: "/channels add ",
        autoSubmit: false,
      },
    ]);
  });

  it("ignores non-slash text and multiline input", () => {
    expect(computeSlashMatches("hello", ctx)).toEqual([]);
    expect(computeSlashMatches("/help\nline2", ctx)).toEqual([]);
  });

  it("detects exact command matches case-insensitively", () => {
    const item = {
      label: "/help",
      argHint: "",
      description: "Show available commands",
      insertText: "/help",
      autoSubmit: true,
    };
    expect(isExactSlashMatch("/HELP ", item)).toBe(true);
    expect(isExactSlashMatch("/he", item)).toBe(false);
  });
});
