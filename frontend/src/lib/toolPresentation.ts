import type { ToolCallRecord } from "../types/api.ts";

const TOOL_LABELS: Readonly<Record<string, string>> = {
  get_patient_overview: "Reviewing patient overview",
  get_condition_details: "Loading condition details",
  save_condition: "Saving condition",
  save_rehab_plan: "Saving rehab plan",
  verify_plan: "Auditing plan safety",
  log_checkin: "Logging check-in",
  search_local_knowledge: "Searching local knowledge",
  list_topic_kbs: "Listing Topic KBs",
  get_topic_kb: "Reading Topic KB",
  read_topic_kb: "Reading Topic KB",
  save_topic_kb: "Saving Topic KB",
  list_exercise_cards: "Listing Exercise Cards",
  get_exercise_card: "Reading Exercise Card",
  get_exercise_cards: "Reading Exercise Cards",
  save_exercise_card: "Saving Exercise Card",
  prepare_exercise_cards: "Preparing Exercise Cards",
  resolve_existing: "Checking existing cards",
  search_demos: "Searching YouTube demos",
  curate_cards: "Saving Exercise Cards",
  research_topic: "Researching topic",
  plan_queries: "Planning queries",
  search_sources: "Searching sources",
  triage_sources: "Triaging sources",
  extract_sources: "Extracting sources",
  search_pubmed: "Searching PubMed",
  fetch_paper_details: "Verifying paper",
  fetch_papers: "Verifying papers",
  fetch_paper_full_text: "Reading PMC full text",
  search_youtube: "Searching YouTube",
  get_youtube_video: "Inspecting YouTube video",
  list_trusted_youtube_channels: "Checking trusted channels",
};

const ARG_SUMMARY_KEYS = [
  "query",
  "topic",
  "slug",
  "slugs",
  "title",
  "name",
  "diagnosis",
  "identifier",
  "identifiers",
  "pmid",
  "doi",
  "video_url_or_id",
  "condition_id",
  "body_area",
] as const;

export interface ToolTimelineGroup {
  call: ToolCallRecord;
  children: ToolCallRecord[];
}

export type ToolOutcomeTarget =
  { kind: "topic" | "exercise"; slug: string } | { kind: "rehab"; conditionId?: number };

export interface ToolOutcomePill {
  key: string;
  label: string;
  toolName: string;
  target?: ToolOutcomeTarget;
}

function truncateText(text: string, maxChars: number): string {
  const collapsed = text.replace(/\s+/g, " ").trim();
  if (collapsed.length <= maxChars) return collapsed;
  return `${collapsed.slice(0, Math.max(1, maxChars - 1)).trimEnd()}…`;
}

export function getBaseToolName(toolName: string): string {
  const trimmed = (toolName || "").trim();
  const colonIdx = trimmed.indexOf(":");
  return colonIdx >= 0 ? trimmed.slice(colonIdx + 1).trim() : trimmed;
}

export function isSubagentCall(toolCall: ToolCallRecord): boolean {
  if (typeof toolCall.is_subagent === "boolean") {
    return toolCall.is_subagent;
  }
  return toolCall.tool_name.includes(":");
}

export function getAgentLabel(toolCall: ToolCallRecord): string {
  let raw = (toolCall.agent || "").trim();
  if (!raw && toolCall.tool_name.includes(":")) {
    raw = toolCall.tool_name.slice(0, toolCall.tool_name.indexOf(":")).trim();
  }
  if (!raw || raw === "rehab_agent") {
    return isSubagentCall(toolCall) ? "Researcher" : "Coach";
  }
  const normalized = raw.replace(/[_-]+/g, " ").trim();
  return normalized.charAt(0).toUpperCase() + normalized.slice(1);
}

export function formatToolLabel(toolName: string): string {
  const base = getBaseToolName(toolName);
  if (!base) return "Running tool";
  const mapped = TOOL_LABELS[base];
  if (mapped) return mapped;
  const cleaned = base.replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();
  if (!cleaned) return "Running tool";
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

export function formatDurationMs(durationMs: number | null | undefined): string {
  if (typeof durationMs !== "number" || !Number.isFinite(durationMs) || durationMs < 0) {
    return "";
  }
  if (durationMs < 1000) {
    return `${Math.round(durationMs)}ms`;
  }
  return `${(durationMs / 1000).toFixed(1)}s`;
}

function formatPriorityArgValue(key: (typeof ARG_SUMMARY_KEYS)[number], value: unknown): string {
  if (value == null) return "";
  if ((key === "slugs" || key === "identifiers") && Array.isArray(value)) {
    const items = value
      .filter((item): item is string => typeof item === "string" && item.trim().length > 0)
      .map((item) => item.trim());
    return items.join(", ");
  }
  if (key === "condition_id" && (typeof value === "number" || typeof value === "string")) {
    const text = String(value).trim();
    return text ? `condition #${text}` : "";
  }
  if (key === "pmid" && (typeof value === "number" || typeof value === "string")) {
    const text = String(value).trim();
    if (!text) return "";
    return /^pmid:/i.test(text) ? text : `PMID:${text}`;
  }
  if (typeof value === "string") {
    return value.trim();
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return "";
}

export function formatToolArgSummary(
  toolInput: Record<string, unknown> | null | undefined,
  maxChars = 90,
): string {
  if (!toolInput || typeof toolInput !== "object") return "";

  for (const key of ARG_SUMMARY_KEYS) {
    if (!(key in toolInput)) continue;
    const formatted = formatPriorityArgValue(key, toolInput[key]);
    if (formatted) {
      return truncateText(formatted, maxChars);
    }
  }

  const fallbackParts: string[] = [];
  for (const [key, value] of Object.entries(toolInput)) {
    if (value == null) continue;
    if (typeof value === "string") {
      const trimmed = value.trim();
      if (trimmed) fallbackParts.push(`${key}: ${trimmed}`);
    } else if (typeof value === "number" || typeof value === "boolean") {
      fallbackParts.push(`${key}: ${String(value)}`);
    }
    if (fallbackParts.length >= 2) break;
  }

  return fallbackParts.length > 0 ? truncateText(fallbackParts.join(" · "), maxChars) : "";
}

export function groupToolCalls(toolCalls: readonly ToolCallRecord[]): ToolTimelineGroup[] {
  const groups: ToolTimelineGroup[] = [];
  const groupById = new Map<string, ToolTimelineGroup>();
  let lastResearchGroup: ToolTimelineGroup | null = null;

  for (const tc of toolCalls) {
    if (!isSubagentCall(tc)) {
      const group: ToolTimelineGroup = { call: tc, children: [] };
      groups.push(group);
      if (tc.tool_use_id) {
        groupById.set(tc.tool_use_id, group);
      }
      const baseName = getBaseToolName(tc.tool_name);
      if (
        baseName === "research_topic" ||
        baseName === "prepare_exercise_cards" ||
        baseName === "save_rehab_plan"
      ) {
        lastResearchGroup = group;
      }
      continue;
    }

    const explicitParentId =
      typeof tc.parent_tool_use_id === "string" ? tc.parent_tool_use_id.trim() : "";

    if (explicitParentId) {
      const parentGroup = groupById.get(explicitParentId);
      if (parentGroup) {
        parentGroup.children.push(tc);
        continue;
      }
      // Orphan sub-agent call whose named parent is not in this turn.
      groups.push({ call: tc, children: [] });
      continue;
    }

    if (lastResearchGroup !== null) {
      lastResearchGroup.children.push(tc);
      continue;
    }

    groups.push({ call: tc, children: [] });
  }

  return groups;
}

export function getLiveStatusText(toolCalls: readonly ToolCallRecord[]): string {
  for (let i = toolCalls.length - 1; i >= 0; i -= 1) {
    const tc = toolCalls[i];
    if (tc && tc.status === "running") {
      const label = formatToolLabel(tc.tool_name);
      return isSubagentCall(tc) ? `${getAgentLabel(tc)} · ${label}…` : `${label}…`;
    }
  }
  return "Thinking…";
}

export function formatSubagentGroupSummary(children: readonly ToolCallRecord[]): string {
  const count = children.length;
  const stepLabel = count === 1 ? "1 step" : `${count} steps`;
  const hasRunning = children.some((tc) => tc.status === "running");
  if (hasRunning) {
    return `${stepLabel} · running…`;
  }
  let totalMs = 0;
  let hasDuration = false;
  for (const child of children) {
    if (typeof child.duration_ms === "number" && Number.isFinite(child.duration_ms)) {
      totalMs += child.duration_ms;
      hasDuration = true;
    }
  }
  const durationText = hasDuration ? formatDurationMs(totalMs) : "";
  return durationText ? `${stepLabel} · ${durationText}` : stepLabel;
}

function slugifyFallback(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function readStringField(obj: unknown, field: string): string {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return "";
  const val = (obj as Record<string, unknown>)[field];
  return typeof val === "string" ? val.trim() : "";
}

function extractPreviewField(preview: string, nestedKey: string, field: string): string {
  const trimmed = (preview || "").trim();
  if (!trimmed) return "";

  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as Record<string, unknown>;
      const nested = readStringField(parsed[nestedKey], field);
      if (nested) return nested;
      return readStringField(parsed, field);
    } catch {
      // Result preview may be truncated JSON; fall back to regex match below.
    }
  }

  const pattern = new RegExp(`"${field}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)+)"`);
  const match = trimmed.match(pattern);
  if (!match?.[1]) return "";
  try {
    return (JSON.parse(`"${match[1]}"`) as string).trim();
  } catch {
    return match[1].trim();
  }
}

function readConditionKey(toolCall: ToolCallRecord): string {
  const raw = toolCall.tool_input?.condition_id;
  if (typeof raw === "number" && Number.isFinite(raw)) return String(raw);
  if (typeof raw === "string" && raw.trim()) return raw.trim();
  return "";
}

function resolveSlug(
  toolCall: ToolCallRecord,
  nestedKey: "kb" | "exercise",
  fallbackInputKey: "topic" | "name",
): string {
  const fromPreview = extractPreviewField(toolCall.result_preview, nestedKey, "slug");
  if (fromPreview) return fromPreview;
  const fromInputSlug = readStringField(toolCall.tool_input, "slug");
  if (fromInputSlug) return fromInputSlug;
  const fromFallback = readStringField(toolCall.tool_input, fallbackInputKey);
  return fromFallback ? slugifyFallback(fromFallback) : "";
}

export function extractToolOutcomes(toolCalls: readonly ToolCallRecord[]): ToolOutcomePill[] {
  const outcomes: ToolOutcomePill[] = [];
  const seenKeys = new Set<string>();

  for (const tc of toolCalls) {
    if (tc.status !== "ok") continue;
    const base = getBaseToolName(tc.tool_name);
    let pill: ToolOutcomePill | null = null;

    if (base === "save_topic_kb") {
      const slug = resolveSlug(tc, "kb", "topic");
      pill = slug
        ? {
            key: `topic:${slug}`,
            label: `Saved Topic KB: ${slug}`,
            toolName: base,
            target: { kind: "topic", slug },
          }
        : {
            key: `save_topic_kb:${tc.tool_use_id}`,
            label: "Saved Topic KB",
            toolName: base,
          };
    } else if (base === "save_exercise_card") {
      const slug = resolveSlug(tc, "exercise", "name");
      pill = slug
        ? {
            key: `exercise:${slug}`,
            label: `Saved Exercise: ${slug}`,
            toolName: base,
            target: { kind: "exercise", slug },
          }
        : {
            key: `save_exercise_card:${tc.tool_use_id}`,
            label: "Saved Exercise Card",
            toolName: base,
          };
    } else if (base === "prepare_exercise_cards") {
      try {
        const parsed = JSON.parse((tc.result_preview || "").trim()) as Record<string, unknown>;
        const rawCards = parsed.cards;
        if (Array.isArray(rawCards) && rawCards.length > 0) {
          for (const item of rawCards) {
            if (!item || typeof item !== "object") continue;
            const slug = readStringField(item, "slug");
            if (!slug) continue;
            const key = `exercise:${slug}`;
            if (!seenKeys.has(key)) {
              seenKeys.add(key);
              outcomes.push({
                key,
                label: `Saved Exercise: ${slug}`,
                toolName: base,
                target: { kind: "exercise", slug },
              });
            }
          }
          continue;
        }
      } catch {
        // Preview may be truncated JSON; fall through to summary pill.
      }
      pill = {
        key: `prepare_exercise_cards:${tc.tool_use_id}`,
        label: "Prepared Exercise Cards",
        toolName: base,
      };
    } else if (base === "save_rehab_plan") {
      // The trace preview can be truncated after the leading receipt status.
      if (/^\s*\{\s*"status"\s*:\s*"needs_clarification"/.test(tc.result_preview ?? "")) continue;
      const condId = readConditionKey(tc);
      const parsedCondId = condId ? Number(condId) : Number.NaN;
      const validCondId =
        Number.isFinite(parsedCondId) && parsedCondId > 0 ? parsedCondId : undefined;
      pill = {
        key: condId ? `save_rehab_plan:${condId}` : "save_rehab_plan",
        label: "Saved Rehab Plan",
        toolName: base,
        target:
          validCondId !== undefined
            ? { kind: "rehab", conditionId: validCondId }
            : { kind: "rehab" },
      };
    } else if (base === "save_condition") {
      const diagnosis =
        readStringField(tc.tool_input, "diagnosis") ||
        extractPreviewField(tc.result_preview, "condition", "diagnosis");
      const label = diagnosis
        ? `Saved Condition: ${truncateText(diagnosis, 36)}`
        : "Saved Condition";
      pill = {
        key: `save_condition:${label.toLowerCase()}`,
        label,
        toolName: base,
      };
    } else if (base === "log_checkin") {
      const condId = readConditionKey(tc);
      pill = {
        key: condId ? `log_checkin:${condId}` : "log_checkin",
        label: "Logged Check-in",
        toolName: base,
      };
    }

    if (pill && !seenKeys.has(pill.key)) {
      seenKeys.add(pill.key);
      outcomes.push(pill);
    }
  }

  return outcomes;
}
