import { describe, expect, it, vi } from "vitest";

import { createApiClient } from "../../api";
import { configWith, testConfig } from "../../test/config";
import { answered, frame } from "../../test/askBackend";
import { SseParser, StreamError, readSse, sseTransport, toAskEvent, transportFor } from "./stream";
import type { AskEvent } from "./types";

function body(...chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
}

async function all<T>(iterable: AsyncIterable<T>): Promise<T[]> {
  const out: T[] = [];
  for await (const item of iterable) out.push(item);
  return out;
}

describe("SSE parsing", () => {
  it("reads whole messages", () => {
    const parser = new SseParser();
    expect(parser.feed("event: status\ndata: {\"a\":1}\n\nevent: done\ndata: {}\n\n")).toEqual([
      { event: "status", data: '{"a":1}' },
      { event: "done", data: "{}" },
    ]);
  });

  it("joins a message split at any point across chunks", () => {
    const text = "event: lane\ndata: {\"route\":\"L1\"}\n\n";
    for (let cut = 1; cut < text.length; cut += 1) {
      const parser = new SseParser();
      const messages = [...parser.feed(text.slice(0, cut)), ...parser.feed(text.slice(cut))];
      expect(messages).toEqual([{ event: "lane", data: '{"route":"L1"}' }]);
    }
  });

  it("accepts CRLF and CR line ends, even a CRLF split across chunks", () => {
    const parser = new SseParser();
    const messages = [
      ...parser.feed("event: a\r\ndata: 1\r"),
      ...parser.feed("\n\r\nevent: b\rdata: 2\r\r"),
    ];
    expect(messages).toEqual([
      { event: "a", data: "1" },
      { event: "b", data: "2" },
    ]);
  });

  it("joins multi-line data, skips comments, strips one leading space", () => {
    const parser = new SseParser();
    expect(parser.feed(": keep-alive\ndata:  two spaces\ndata:line2\nid: 7\n\n")).toEqual([
      { event: "message", data: " two spaces\nline2" },
    ]);
  });

  it("flushes a last message with no blank line after it", () => {
    const parser = new SseParser();
    expect(parser.feed("event: done\ndata: {}")).toEqual([]);
    expect(parser.flush()).toEqual([{ event: "done", data: "{}" }]);
  });

  it("decodes UTF-8 split inside a character", async () => {
    const bytes = new TextEncoder().encode('data: {"type":"x","text":"₹12,34,567"}\n\n');
    const split = bytes.indexOf(0xe2) + 1; // inside the ₹
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(bytes.slice(0, split));
        controller.enqueue(bytes.slice(split));
        controller.close();
      },
    });
    const [message] = await all(readSse(stream));
    expect(message?.data).toContain("₹12,34,567");
  });
});

describe("ask events", () => {
  it("are typed from their data", () => {
    const event = toAskEvent({ event: "status", data: '{"type":"status","stage":"route","message":"Reading"}' });
    expect(event).toEqual({ type: "status", stage: "route", message: "Reading" });
  });

  it.each([
    ["not json", { event: "status", data: "{oops" }, /unreadable data/],
    ["unknown type", { event: "message", data: '{"type":"telepathy"}' }, /unknown event "telepathy"/],
    ["mislabelled", { event: "done", data: '{"type":"status"}' }, /labelled a "status" event as "done"/],
  ])("refuse %s", (_, message, error) => {
    expect(() => toAskEvent(message)).toThrow(error);
  });
});

function streamingApi(response: Response | Error) {
  const api = createApiClient(testConfig);
  const stream = vi.fn(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  return { api: { ...api, stream }, stream };
}

describe("the SSE transport", () => {
  it("streams every event up to done", async () => {
    const events = answered("s-1", 1);
    const { api, stream } = streamingApi(new Response(body(...events.map(frame))));
    const signal = new AbortController().signal;
    const got = await all(sseTransport(api, { question: "q" }, signal));
    expect(got.map((e) => e.type)).toEqual(events.map((e) => e.type));
    expect(stream).toHaveBeenCalledWith("ask", undefined, { question: "q" }, signal);
  });

  it("fails when the connection closes before done", async () => {
    const events = answered("s-1", 1).slice(0, 3);
    const { api } = streamingApi(new Response(body(...events.map(frame))));
    const got: AskEvent[] = [];
    await expect(async () => {
      for await (const event of sseTransport(api, { question: "q" }, new AbortController().signal)) got.push(event);
    }).rejects.toThrow(StreamError);
    expect(got).toHaveLength(3); // what arrived is still delivered
  });

  it("stops quietly when aborted", async () => {
    const controller = new AbortController();
    const { api } = streamingApi(new Response(body(...answered("s-1", 1).slice(0, 1).map(frame))));
    const got: AskEvent[] = [];
    for await (const event of sseTransport(api, { question: "q" }, controller.signal)) {
      got.push(event);
      controller.abort();
    }
    expect(got).toHaveLength(1);
  });

  it("is chosen by UI_STREAM_TRANSPORT", async () => {
    expect(transportFor(testConfig)).toBe(sseTransport);
    const websocket = { ...configWith({}), ui: { ...testConfig.ui, streamTransport: "websocket" as const } };
    const transport = transportFor(websocket);
    await expect(all(transport(createApiClient(testConfig), { question: "q" }, new AbortController().signal))).rejects.toThrow(
      /websocket transport isn't served/,
    );
  });
});
