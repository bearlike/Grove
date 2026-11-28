/**
 * One `EventSource` per stream URL for the WHOLE browser, shared by every tab.
 *
 * WHY. Over HTTP/1.1 a browser opens at most six connections to one host, and
 * that pool is shared by every tab. A workspace page holds up to three SSE
 * streams that never finish (`/events`, its fleet or pane stream, the live
 * pulse), so measured 2026-11-19 in Chromium: one tab held 3 connections, a
 * second tab took all 6, and a third page then could not load at all (>20 s,
 * every fetch queued behind streams). The daemon was answering in ~1 ms the
 * whole time — it served 36 concurrent streams with no latency change. The
 * cost was O(tabs × streams) connections against a fixed pool of 6; here it is
 * O(distinct streams in visible tabs), with `/events` costing one for all.
 *
 * This file is the logic the SharedWorker runs (`sse-worker.ts` only wires
 * ports to it), kept free of worker globals so it is testable with fakes.
 *
 * A tab joining a stream that is already open missed the frames that built
 * its state, so the hub keeps a replay of frames since the last complete one
 * (a snapshot replaces everything before it). Bounded by count AND bytes; on
 * overflow the source restarts, which hands every subscriber a fresh snapshot.
 */

/** Every event name a Grove stream sends; listeners are attached per name. */
export const STREAM_EVENT_NAMES = [
  "fleet_snapshot",
  "snapshot",
  "session_activity",
  "workspace_changed",
  "catalog_changed",
  "workspace_source_changed",
  "heartbeat",
  "pane_snapshot",
  "live_pulse",
] as const;

/** Frames that carry the whole state: a joiner needs nothing older. */
const COMPLETE_FRAMES = new Set(["snapshot", "fleet_snapshot", "pane_snapshot", "live_pulse"]);

/** A live `/events` delta is ~4 KB and its snapshot ~55 KB (measured), so this
 * holds minutes of deltas before a restart; the byte cap is the real bound. */
export const REPLAY_MAX_FRAMES = 256;
export const REPLAY_MAX_BYTES = 2_000_000;

/** Several tabs asking for a fresh snapshot in one burst share one restart. */
export const FRESH_WINDOW_MS = 1_000;

export type HubRequest =
  | { op: "open"; id: number; url: string; fresh?: boolean }
  | { op: "close"; id: number }
  | { op: "bye" };

export type HubMessage =
  | { id: number; type: "open" }
  | { id: number; type: "error" }
  | { id: number; type: "event"; name: string; data: string; lastEventId: string };

export interface HubPort {
  postMessage(message: HubMessage): void;
}

/** The slice of `EventSource` the hub uses, so tests can hand it a fake. */
export interface HubSource {
  readonly readyState: number;
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
}

type Frame = { name: string; data: string; lastEventId: string };
type Sub = { port: HubPort; id: number };
type Stream = { url: string; source: HubSource; subs: Set<Sub>; replay: Frame[]; bytes: number; openedAt: number };

const OPEN = 1;
const CLOSED = 2;

/** A resume id is per-connection state; the stream itself is the same one. */
export function streamKey(url: string): string {
  const [path, query = ""] = url.split("?");
  const params = new URLSearchParams(query);
  params.delete("last_event_id");
  const rest = params.toString();
  return rest ? `${path}?${rest}` : path!;
}

export class StreamHub {
  private readonly streams = new Map<string, Stream>();
  private readonly ports = new Map<HubPort, Map<number, { key: string; sub: Sub }>>();

  constructor(
    private readonly makeSource: (url: string) => HubSource,
    private readonly now: () => number = Date.now,
  ) {}

  handle(port: HubPort, request: HubRequest): void {
    if (request.op === "open") this.open(port, request.id, request.url, request.fresh ?? false);
    else if (request.op === "close") this.close(port, request.id);
    else this.drop(port);
  }

  /** Streams held — at most one connection each, which is what the six-slot pool sees. */
  get connections(): number {
    return this.streams.size;
  }

  private open(port: HubPort, id: number, url: string, fresh: boolean): void {
    this.close(port, id);
    const key = streamKey(url);
    let stream = this.streams.get(key);
    if (stream && (stream.source.readyState === CLOSED || (fresh && this.now() - stream.openedAt > FRESH_WINDOW_MS))) {
      this.restart(stream);
    }
    if (!stream) {
      // Dropping the resume id costs one snapshot and keeps every joiner on
      // the same footing: a resumed stream sends no snapshot to replay.
      stream = { url: key, source: undefined as unknown as HubSource, subs: new Set(), replay: [], bytes: 0, openedAt: 0 };
      this.streams.set(key, stream);
      this.attach(stream);
    }
    const sub = { port, id };
    stream.subs.add(sub);
    let owned = this.ports.get(port);
    if (!owned) this.ports.set(port, (owned = new Map()));
    owned.set(id, { key, sub });
    if (stream.source.readyState === OPEN && !COMPLETE_FRAMES.has(stream.replay[0]?.name ?? "")) {
      // Open but nothing complete to replay (a native retry resumed without a
      // snapshot): only a new connection can give this joiner its base.
      this.restart(stream);
    } else if (stream.source.readyState === OPEN) {
      port.postMessage({ id, type: "open" });
      for (const frame of stream.replay) port.postMessage({ id, type: "event", ...frame });
    }
  }

  private close(port: HubPort, id: number): void {
    const owned = this.ports.get(port);
    const entry = owned?.get(id);
    if (!owned || !entry) return;
    owned.delete(id);
    if (owned.size === 0) this.ports.delete(port);
    const stream = this.streams.get(entry.key);
    if (!stream) return;
    stream.subs.delete(entry.sub);
    if (stream.subs.size === 0) {
      stream.source.close();
      this.streams.delete(entry.key);
    }
  }

  /** A tab went away: release everything it held. */
  private drop(port: HubPort): void {
    for (const id of [...(this.ports.get(port)?.keys() ?? [])]) this.close(port, id);
  }

  private restart(stream: Stream): void {
    stream.source.close();
    this.attach(stream);
  }

  private attach(stream: Stream): void {
    const source = this.makeSource(stream.url);
    stream.source = source;
    stream.replay = [];
    stream.bytes = 0;
    stream.openedAt = this.now();
    const live = (): boolean => stream.source === source;
    const broadcast = (message: (id: number) => HubMessage): void => {
      for (const { port, id } of stream.subs) port.postMessage(message(id));
    };
    source.addEventListener("open", () => {
      if (live()) broadcast((id) => ({ id, type: "open" }));
    });
    source.addEventListener("error", () => {
      if (!live()) return;
      // A native retry may resume without a snapshot; nothing buffered so far
      // is a safe base for a joiner any more.
      stream.replay = [];
      stream.bytes = 0;
      broadcast((id) => ({ id, type: "error" }));
    });
    for (const name of STREAM_EVENT_NAMES) {
      source.addEventListener(name, (event) => {
        if (!live()) return;
        const frame = { name, data: event.data, lastEventId: event.lastEventId };
        broadcast((id) => ({ id, type: "event", ...frame }));
        this.remember(stream, frame);
      });
    }
  }

  private remember(stream: Stream, frame: Frame): void {
    if (frame.name === "heartbeat") return;
    if (COMPLETE_FRAMES.has(frame.name)) {
      stream.replay = [];
      stream.bytes = 0;
    }
    stream.replay.push(frame);
    stream.bytes += frame.data.length;
    if (stream.replay.length > REPLAY_MAX_FRAMES || stream.bytes > REPLAY_MAX_BYTES) this.restart(stream);
  }
}
