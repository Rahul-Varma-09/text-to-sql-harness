/**
 * Reading the ask stream. The transport comes from UI_STREAM_TRANSPORT: `sse` reads the API's
 * server-sent events over `fetch` (an `EventSource` can't POST or send a bearer token);
 * `websocket` is accepted by the config but the API doesn't serve it yet, so it says so.
 *
 * The SSE parser follows the HTML spec's rules: lines end in LF, CRLF or CR (even split across
 * network chunks); `event:` names the event, `data:` lines join with newlines, a line starting
 * with `:` is a comment, a blank line dispatches. A stream that ends before `done` is an error:
 * an answer is never shown as complete when the connection dropped half-way.
 */
import type { ApiClient } from "../../api";
import type { RuntimeConfig } from "../../config";
import { EVENT_TYPES, type AskEvent, type AskRequest } from "./types";

export interface SseMessage {
  readonly event: string;
  readonly data: string;
}

export class StreamError extends Error {
  override name = "StreamError";
}

/** Incremental SSE parsing: feed text as it arrives, get whole messages back. */
export class SseParser {
  private buffer = "";
  private event = "";
  private data: string[] = [];
  private pendingCr = false;

  feed(text: string): SseMessage[] {
    let chunk = text;
    if (this.pendingCr && chunk.startsWith("\n")) chunk = chunk.slice(1); // CRLF split in two
    this.pendingCr = false;
    this.buffer += chunk;
    const messages: SseMessage[] = [];
    for (;;) {
      const match = /\r\n|\r|\n/.exec(this.buffer);
      if (!match) break;
      if (match[0] === "\r" && match.index === this.buffer.length - 1) {
        // a lone CR at the end may be the first half of CRLF: take the line, skip a next LF
        this.pendingCr = true;
      }
      const line = this.buffer.slice(0, match.index);
      this.buffer = this.buffer.slice(match.index + match[0].length);
      const message = this.line(line);
      if (message) messages.push(message);
    }
    return messages;
  }

  /** The last message when the stream ends without a trailing blank line. */
  flush(): SseMessage[] {
    const messages = this.buffer ? this.feed("\n") : [];
    const last = this.line("");
    return last ? [...messages, last] : messages;
  }

  private line(line: string): SseMessage | null {
    if (line === "") {
      if (this.data.length === 0) {
        this.event = "";
        return null;
      }
      const message = { event: this.event || "message", data: this.data.join("\n") };
      this.event = "";
      this.data = [];
      return message;
    }
    if (line.startsWith(":")) return null; // a comment (keep-alive)
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") this.event = value;
    else if (field === "data") this.data.push(value);
    return null; // `id` and `retry` don't apply to a one-shot answer stream
  }
}

/** An SSE message as a typed ask event; anything else is a protocol error. */
export function toAskEvent(message: SseMessage): AskEvent {
  let parsed: unknown;
  try {
    parsed = JSON.parse(message.data);
  } catch {
    throw new StreamError(`The answer stream sent unreadable data for "${message.event}".`);
  }
  const type = (parsed as { type?: unknown } | null)?.type;
  if (typeof type !== "string" || !EVENT_TYPES.has(type as AskEvent["type"])) {
    throw new StreamError(`The answer stream sent an unknown event "${String(type)}".`);
  }
  if (message.event !== "message" && message.event !== type) {
    throw new StreamError(`The answer stream labelled a "${type}" event as "${message.event}".`);
  }
  return parsed as AskEvent;
}

/** Every SSE message in a response body, decoded as it arrives. */
export async function* readSse(body: ReadableStream<Uint8Array>): AsyncGenerator<SseMessage> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      yield* parser.feed(decoder.decode(value, { stream: true }));
    }
    yield* parser.feed(decoder.decode());
    yield* parser.flush();
  } finally {
    reader.releaseLock();
  }
}

export type AskTransport = (
  api: ApiClient,
  request: AskRequest,
  signal: AbortSignal,
) => AsyncGenerator<AskEvent>;

/** Server-sent events over fetch. Ends with `done`, or throws. */
export async function* sseTransport(
  api: ApiClient,
  request: AskRequest,
  signal: AbortSignal,
): AsyncGenerator<AskEvent> {
  const response = await api.stream("ask", undefined, request, signal);
  if (!response.body) throw new StreamError("The answer stream had no body.");
  let finished = false;
  for await (const message of readSse(response.body)) {
    const event = toAskEvent(message);
    yield event;
    if (event.type === "done") {
      finished = true;
      break;
    }
  }
  if (!finished && !signal.aborted) {
    throw new StreamError("The connection closed before the answer was complete.");
  }
}

// eslint-disable-next-line require-yield -- a transport that refuses before streaming anything
async function* websocketTransport(): AsyncGenerator<AskEvent> {
  throw new StreamError(
    "The websocket transport isn't served by the API yet; set UI_STREAM_TRANSPORT=sse.",
  );
}

export function transportFor(config: RuntimeConfig): AskTransport {
  return config.ui.streamTransport === "sse" ? sseTransport : websocketTransport;
}
