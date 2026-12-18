import type {
  CommandsResponse,
  CreateSessionResponse,
  HealthResponse,
  SessionMessagesResponse,
  SessionsResponse,
  SlashCommandResult,
} from "../types/api.ts";
import { extractHttpError } from "./http.ts";

export async function fetchHealthApi(): Promise<HealthResponse | null> {
  const res = await fetch("/api/health");
  if (!res.ok) return null;
  return (await res.json()) as HealthResponse;
}

export async function fetchSessionsApi(): Promise<SessionsResponse | null> {
  const res = await fetch("/api/sessions");
  if (!res.ok) return null;
  return (await res.json()) as SessionsResponse;
}

export async function fetchCommandsApi(): Promise<CommandsResponse | null> {
  const res = await fetch("/api/commands");
  if (!res.ok) return null;
  return (await res.json()) as CommandsResponse;
}

export async function fetchSessionMessagesApi(
  sessionId: string,
  signal?: AbortSignal,
): Promise<SessionMessagesResponse | null> {
  const res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/messages`, {
    signal,
  });
  if (!res.ok) return null;
  return (await res.json()) as SessionMessagesResponse;
}

export async function createSessionApi(optionalName = ""): Promise<CreateSessionResponse | null> {
  const res = await fetch("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: optionalName || null }),
  });
  if (!res.ok) return null;
  return (await res.json()) as CreateSessionResponse;
}

export async function executeSlashCommandApi(
  sessionId: string,
  rawCommand: string,
): Promise<SlashCommandResult> {
  const res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/command`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ command: rawCommand }),
  });
  if (!res.ok) {
    throw new Error(await extractHttpError(res, "Command failed"));
  }
  return (await res.json()) as SlashCommandResult;
}

export async function startChatStreamApi(
  sessionId: string,
  message: string,
  signal: AbortSignal,
): Promise<Response> {
  return fetch(`/api/sessions/${encodeURIComponent(sessionId)}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message }),
    signal,
  });
}
