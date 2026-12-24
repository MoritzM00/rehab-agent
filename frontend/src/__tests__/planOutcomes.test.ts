import { expect, it } from "vitest";
import { extractToolOutcomes } from "../lib/toolPresentation.ts";

it("only shows a saved plan after equipment clarification completes", () => {
  const request = {
    tool_use_id: "ask",
    tool_name: "save_rehab_plan",
    tool_input: { condition_id: 1 },
    status: "ok" as const,
    duration_ms: 10,
    error: null,
    result_preview: '{\n  "status": "needs_clarification", "missing_equipment": [',
    agent: "rehab_agent",
    is_subagent: false,
    parent_tool_use_id: null,
  };
  expect(extractToolOutcomes([request])).toEqual([]);
  const saved = { ...request, tool_use_id: "resume", result_preview: '{"status":"saved"}' };
  expect(extractToolOutcomes([request, saved])).toMatchObject([{ label: "Saved Rehab Plan" }]);
});
