/** Shared HTTP, URL safety, and AbortError utilities. */

export function isAbortError(err: unknown): boolean {
  return (err instanceof DOMException || err instanceof Error) && err.name === "AbortError";
}

export function isSafeHttpUrl(url: string | null | undefined): url is string {
  return typeof url === "string" && /^https?:\/\//i.test(url.trim());
}

function formatErrorDetail(rawDetail: unknown): string {
  if (typeof rawDetail === "string") {
    return rawDetail.trim();
  }
  if (Array.isArray(rawDetail)) {
    const messages: string[] = [];
    for (const item of rawDetail) {
      if (typeof item === "string" && item.trim()) {
        messages.push(item.trim());
      } else if (
        item !== null &&
        typeof item === "object" &&
        "msg" in item &&
        typeof item.msg === "string" &&
        item.msg.trim()
      ) {
        messages.push(item.msg.trim());
      }
    }
    return messages.join("; ");
  }
  if (typeof rawDetail === "number" || typeof rawDetail === "boolean") {
    return String(rawDetail);
  }
  return "";
}

export async function extractHttpError(
  response: Pick<Response, "status" | "json">,
  fallback: string,
): Promise<string> {
  let detail = `${fallback} (${response.status})`;
  try {
    const errJson: unknown = await response.json();
    if (errJson !== null && typeof errJson === "object" && "detail" in errJson) {
      const formatted = formatErrorDetail(errJson.detail);
      if (formatted) {
        detail = formatted;
      }
    }
  } catch {
    // Ignore JSON parse failures on non-JSON error responses.
  }
  return detail;
}

export async function getJson<T>(
  url: string,
  signal: AbortSignal | undefined,
  fallback: string,
): Promise<T> {
  const res = await fetch(url, { signal });
  if (!res.ok) {
    throw new Error(await extractHttpError(res, fallback));
  }
  return (await res.json()) as T;
}
