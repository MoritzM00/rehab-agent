import type { ToolStatus } from "../types/api.ts";

const ALLOWED_TOOL_STATUSES: ReadonlySet<string> = new Set<ToolStatus>([
  "running",
  "ok",
  "error",
  "cancelled",
  "interrupted",
]);

export function sanitizeToolStatus(
  rawStatus: string | undefined,
  fallback: ToolStatus = "running",
): ToolStatus {
  const status = String(rawStatus ?? "").toLowerCase();
  return ALLOWED_TOOL_STATUSES.has(status) ? (status as ToolStatus) : fallback;
}

export function formatNumber(n: number | null | undefined): string {
  return typeof n === "number" ? n.toLocaleString() : "0";
}

export function previewJson(value: unknown, maxChars = 110): string {
  let text = "";
  try {
    text = typeof value === "string" ? value : JSON.stringify(value);
  } catch {
    text = String(value ?? "");
  }
  const compact = text.replace(/\s+/g, " ").trim();
  if (compact === "{}") return "";
  return compact.length <= maxChars ? compact : `${compact.slice(0, maxChars).trimEnd()}...`;
}

export function stringifyJsonPretty(value: unknown): string {
  try {
    return JSON.stringify(value ?? {}, null, 2);
  } catch {
    return String(value ?? "");
  }
}
