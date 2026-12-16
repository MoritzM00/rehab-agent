/**
 * Server-Sent Events (SSE) stream reader and shared HTTP error extractor.
 */

export interface SseEvent {
  event: string;
  data: Record<string, unknown>;
}

export async function extractHttpError(
  response: Pick<Response, "status" | "json">,
  fallback: string,
): Promise<string> {
  let detail = `${fallback} (${response.status})`;
  try {
    const errJson: unknown = await response.json();
    if (
      errJson !== null &&
      typeof errJson === "object" &&
      "detail" in errJson &&
      errJson.detail != null &&
      errJson.detail !== ""
    ) {
      detail = String(errJson.detail);
    }
  } catch {
    // Ignore JSON parse failures on non-JSON error responses.
  }
  return detail;
}

export function parseSseBlock(rawBlock: string): SseEvent | null {
  let eventName = "message";
  const dataLines: string[] = [];
  for (const line of rawBlock.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) return null;
  const rawPayload = dataLines.join("\n");
  try {
    const parsed: unknown = JSON.parse(rawPayload);
    if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
      return { event: eventName, data: parsed as Record<string, unknown> };
    }
    return { event: eventName, data: { raw: parsed } };
  } catch {
    return { event: eventName, data: { raw: rawPayload } };
  }
}

function drainSseBlocks(
  buffer: string,
  onEvent: (event: string, data: Record<string, unknown>) => void,
): string {
  let remaining = buffer;
  let sepIdx = remaining.indexOf("\n\n");
  while (sepIdx !== -1) {
    const block = remaining.slice(0, sepIdx);
    remaining = remaining.slice(sepIdx + 2);
    sepIdx = remaining.indexOf("\n\n");

    const parsed = parseSseBlock(block);
    if (parsed) {
      onEvent(parsed.event, parsed.data);
    }
  }
  return remaining;
}

export async function streamSseResponse(
  response: { body: ReadableStream<Uint8Array> | null },
  onEvent: (event: string, data: Record<string, unknown>) => void,
): Promise<void> {
  if (!response.body) {
    throw new Error("Streaming response body is unavailable in this browser.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let pendingCR = false;

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;

      let chunk = decoder.decode(value, { stream: true });
      if (pendingCR) {
        chunk = `\r${chunk}`;
        pendingCR = false;
      }
      if (chunk.endsWith("\r")) {
        pendingCR = true;
        chunk = chunk.slice(0, -1);
      }

      buffer += chunk;
      buffer = buffer.replace(/\r\n?/g, "\n");
      buffer = drainSseBlocks(buffer, onEvent);
    }

    // Flush final UTF-8 bytes and any trailing CR/event without a closing blank line.
    const trailing = decoder.decode();
    if (pendingCR) {
      buffer += "\r";
    }
    if (trailing) {
      buffer += trailing;
    }
    buffer = buffer.replace(/\r\n?/g, "\n");
    buffer = drainSseBlocks(buffer, onEvent);

    if (buffer.trim()) {
      const parsed = parseSseBlock(buffer);
      if (parsed) {
        onEvent(parsed.event, parsed.data);
      }
    }
  } catch (err) {
    try {
      await reader.cancel();
    } catch {
      // Ignore secondary cancel failures.
    }
    throw err;
  } finally {
    reader.releaseLock();
  }
}
