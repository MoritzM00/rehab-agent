import { describe, expect, it } from "vitest";
import { extractHttpError, parseSseBlock, streamSseResponse } from "../lib/sse.ts";

describe("sse", () => {
  it("handles split CRLF chunks and trailing EOF block", async () => {
    const enc = new TextEncoder();
    const chunks = [
      enc.encode("event: text_delta\r"),
      enc.encode('\ndata: {"text":"hello"}\r\n\r'),
      enc.encode('\nevent: done\ndata: {"ok":true}'),
    ];

    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      },
    });

    const events: Array<{ event: string; data: Record<string, unknown> }> = [];
    await streamSseResponse({ body: stream }, (event, data) => {
      events.push({ event, data });
    });

    expect(events).toEqual([
      { event: "text_delta", data: { text: "hello" } },
      { event: "done", data: { ok: true } },
    ]);
  });

  it("wraps non-object JSON payloads and releases reader lock on handler error", async () => {
    expect(parseSseBlock("event: test\ndata: null")).toEqual({
      event: "test",
      data: { raw: null },
    });

    const enc = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(enc.encode('event: text_delta\ndata: {"text":"hi"}\n\n'));
        controller.close();
      },
    });

    await expect(
      streamSseResponse({ body: stream }, () => {
        throw new Error("handler boom");
      }),
    ).rejects.toThrow("handler boom");

    expect(stream.locked).toBe(false);
  });

  it("extracts detail from JSON HTTP errors and falls back cleanly", async () => {
    const jsonResp = {
      status: 503,
      json: async () => ({ detail: "GEMINI_API_KEY is missing" }),
    };
    expect(await extractHttpError(jsonResp, "Request failed")).toBe("GEMINI_API_KEY is missing");

    const plainResp = {
      status: 500,
      json: async () => {
        throw new Error("not json");
      },
    };
    expect(await extractHttpError(plainResp, "Request failed")).toBe("Request failed (500)");

    const validationResp = {
      status: 422,
      json: async () => ({
        detail: [
          {
            type: "string_too_long",
            loc: ["query", "q"],
            msg: "String should have at most 200 characters",
          },
          { type: "missing", loc: ["body", "message"], msg: "Field required" },
        ],
      }),
    };
    expect(await extractHttpError(validationResp, "Search failed")).toBe(
      "String should have at most 200 characters; Field required",
    );
  });
});
