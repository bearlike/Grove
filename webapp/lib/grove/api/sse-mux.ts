/**
 * Every Grove stream over ONE browser connection.
 *
 * WHY. Sharing a stream between tabs (`sse-hub.ts`) made `/events` cost one
 * connection, but each visible workspace still added its own fleet, pane and
 * pulse streams, and HTTP/1.1 gives a browser six connections per host for
 * everything. Measured 2026-11-20 in the browser of a person with a few
 * workspaces on screen: five sockets held by streams for as long as the tabs
 * were open, one left for every page load and API read. Any slow request then
 * queued the whole app behind it, and a sixth stream froze it outright.
 *
 * The BFF's `/mux` route holds one response open per browser and relays any
 * number of daemon streams down it, each frame tagged with the stream's key.
 * Connections become O(1) in tabs AND in streams. Subscriptions change by a
 * short POST, so the long-lived response is never torn down to add one.
 *
 * This file is the shared, pure part: the wire shape, the path allowlist and
 * frame parser the route uses, and the client the SharedWorker runs.
 */
import type { HubSource } from "./sse-hub";

/** The one SSE event name on the mux connection. */
export const MUX_EVENT = "mux";

/** `e` is the stream's own event name, or `@open` / `@error` for its lifecycle
 * (`d` is then the upstream HTTP status, `0` for a dropped connection). */
export type MuxFrame = { k: string; e: string; d?: string; i?: string };

export type MuxRequest = { sid: string; op: "open" | "close"; key: string; path?: string };

/** The daemon routes that answer with SSE. The BFF proxies these as streams,
 * and the mux relays nothing else. */
export function isEventStreamPath(path: string[]): boolean {
  return (path.length === 1 && path[0] === "events") || (path.length === 3 && path[0] === "workspaces" && path[2] === "live") || (path.length === 4 && path[0] === "workspaces" && path[2] === "pane" && path[3] === "stream") || (path.length === 4 && path[0] === "workspaces" && path[2] === "fleet" && path[3] === "stream");
}

export type SseFrame = { event: string; data: string; id?: string };

/** Split complete SSE frames off the front of `buffer`; `rest` is the unfinished tail. */
export function takeSseFrames(buffer: string): { frames: SseFrame[]; rest: string } {
  const frames: SseFrame[] = [];
  let start = 0;
  for (let end = buffer.indexOf("\n\n", start); end !== -1; end = buffer.indexOf("\n\n", start)) {
    let event = "message";
    let id: string | undefined;
    const data: string[] = [];
    for (const line of buffer.slice(start, end).split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      else if (line.startsWith("id:")) id = line.slice(3).trim();
    }
    // A frame with no data (a `: comment`) dispatches nothing, per the SSE spec.
    if (data.length > 0) frames.push({ event, data: data.join("\n"), ...(id === undefined ? {} : { id }) });
    start = end + 2;
  }
  return { frames, rest: buffer.slice(start) };
}

/** How long a dropped stream waits before it is asked for again. */
export const MUX_RETRY_MS = 3_000;

const CONNECTING = 0;
const OPEN = 1;
const CLOSED = 2;

type Listener = (event: MessageEvent<string>) => void;

/** The slice of `EventSource` the mux connection itself needs. */
export interface MuxTransport {
  readonly readyState: number;
  addEventListener(type: string, listener: Listener): void;
  close(): void;
}

class MuxStream implements HubSource {
  readyState = CONNECTING;
  retry: ReturnType<typeof setTimeout> | null = null;
  private readonly listeners = new Map<string, Listener[]>();

  constructor(
    readonly path: string,
    private readonly release: () => void,
  ) {}

  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  dispatch(type: string, data = "", lastEventId = ""): void {
    for (const listener of this.listeners.get(type) ?? []) listener({ data, lastEventId } as MessageEvent<string>);
  }

  close(): void {
    this.readyState = CLOSED;
    this.release();
  }
}

/**
 * The worker's end: hands out `EventSource`-shaped streams that all ride one
 * connection, which exists only while at least one stream does.
 */
export class MuxClient {
  private transport: MuxTransport | null = null;
  private sid = "";
  private nextKey = 1;
  private readonly streams = new Map<string, MuxStream>();

  constructor(
    private readonly base: string,
    private readonly connect: (url: string) => MuxTransport,
    private readonly post: (request: MuxRequest) => Promise<boolean>,
    private readonly newSid: () => string,
  ) {}

  /** Whether `url` is one the mux can carry (everything under the BFF prefix). */
  carries(url: string): boolean {
    return url.startsWith(`${this.base}/`);
  }

  open(url: string): HubSource {
    const key = String(this.nextKey++);
    const stream = new MuxStream(url.slice(this.base.length), () => this.release(key));
    this.streams.set(key, stream);
    if (this.ensureTransport().readyState === OPEN) this.subscribe(key, stream);
    return stream;
  }

  private ensureTransport(): MuxTransport {
    if (this.transport && this.transport.readyState !== CLOSED) return this.transport;
    this.sid = this.newSid();
    const transport = this.connect(`${this.base}/mux?sid=${this.sid}`);
    this.transport = transport;
    const live = (): boolean => this.transport === transport;
    // Fires on the first connect and after every native retry. The BFF forgets a
    // browser when its connection drops, so every stream is asked for again.
    transport.addEventListener("open", () => {
      if (live()) for (const [key, stream] of this.streams) this.subscribe(key, stream);
    });
    transport.addEventListener("error", () => {
      if (!live()) return;
      for (const stream of this.streams.values()) this.fail(stream, transport.readyState === CLOSED);
    });
    transport.addEventListener(MUX_EVENT, (event) => {
      if (live()) this.receive(JSON.parse(event.data) as MuxFrame);
    });
    return transport;
  }

  private subscribe(key: string, stream: MuxStream): void {
    void this.post({ sid: this.sid, op: "open", key, path: stream.path }).then((accepted) => {
      if (!accepted && this.streams.get(key) === stream) this.retryLater(key, stream);
    });
  }

  private receive(frame: MuxFrame): void {
    const stream = this.streams.get(frame.k);
    if (!stream) return;
    if (frame.e === "@open") {
      stream.readyState = OPEN;
      stream.dispatch("open");
    } else if (frame.e === "@error") {
      const status = Number(frame.d ?? 0);
      // A 4xx is the daemon's answer (a killed workspace, no pane): final, as
      // it is for a native EventSource. Anything else is a drop worth retrying.
      if (status >= 400 && status < 500) this.fail(stream, true);
      else this.retryLater(frame.k, stream);
    } else {
      stream.dispatch(frame.e, frame.d ?? "", frame.i ?? "");
    }
  }

  private fail(stream: MuxStream, final: boolean): void {
    stream.readyState = final ? CLOSED : CONNECTING;
    stream.dispatch("error");
  }

  private retryLater(key: string, stream: MuxStream): void {
    this.fail(stream, false);
    if (stream.retry !== null) return;
    stream.retry = setTimeout(() => {
      stream.retry = null;
      if (this.streams.get(key) === stream && this.transport?.readyState === OPEN) this.subscribe(key, stream);
    }, MUX_RETRY_MS);
  }

  private release(key: string): void {
    const stream = this.streams.get(key);
    if (!stream) return;
    this.streams.delete(key);
    if (stream.retry !== null) clearTimeout(stream.retry);
    stream.retry = null;
    if (this.transport?.readyState === OPEN) void this.post({ sid: this.sid, op: "close", key });
    if (this.streams.size === 0) {
      // Nothing is being watched: hold no connection at all.
      this.transport?.close();
      this.transport = null;
    }
  }
}
