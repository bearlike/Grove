import { describe, expect, it } from "vitest";

import { FRESH_WINDOW_MS, REPLAY_MAX_FRAMES, StreamHub, streamKey, type HubMessage, type HubSource } from "@/lib/grove/api/sse-hub";

class FakeSource implements HubSource {
  readyState = 0;
  private listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close(): void {
    this.readyState = 2;
  }
  emit(type: string, data = "", lastEventId = ""): void {
    if (type === "open") this.readyState = 1;
    for (const listener of this.listeners.get(type) ?? []) listener({ data, lastEventId } as MessageEvent<string>);
  }
}

function setup() {
  const sources: FakeSource[] = [];
  let now = 0;
  const hub = new StreamHub((url) => {
    const source = new FakeSource(url);
    sources.push(source);
    return source;
  }, () => now);
  const port = () => {
    const seen: HubMessage[] = [];
    return { seen, postMessage: (message: HubMessage) => seen.push(message) };
  };
  return { hub, sources, port, tick: (ms: number) => (now += ms) };
}

const frames = (seen: HubMessage[]) => seen.map((m) => (m.type === "event" ? `${m.name}:${m.data}` : m.type));

describe("StreamHub", () => {
  it("shares one connection for one stream across every tab, and closes it with the last one", () => {
    const { hub, sources, port } = setup();
    const tabs = Array.from({ length: 12 }, port);
    tabs.forEach((tab, i) => hub.handle(tab, { op: "open", id: 1, url: i % 2 ? "/events?last_event_id=9" : "/events" }));
    expect(sources).toHaveLength(1);
    expect(sources[0]!.url).toBe("/events");
    tabs.forEach((tab) => hub.handle(tab, { op: "bye" }));
    expect(hub.connections).toBe(0);
    expect(sources[0]!.readyState).toBe(2);
  });

  it("replays a joiner from the last snapshot, not from the start", () => {
    const { hub, sources, port } = setup();
    const first = port();
    hub.handle(first, { op: "open", id: 1, url: "/events" });
    const source = sources[0]!;
    source.emit("open");
    source.emit("snapshot", "s1");
    source.emit("session_activity", "d1");
    source.emit("snapshot", "s2");
    source.emit("heartbeat", "{}");
    source.emit("session_activity", "d2");
    const late = port();
    hub.handle(late, { op: "open", id: 7, url: "/events" });
    expect(frames(late.seen)).toEqual(["open", "snapshot:s2", "session_activity:d2"]);
    expect(late.seen.every((m) => m.id === 7)).toBe(true);
    expect(frames(first.seen)).toContain("heartbeat:{}");
  });

  it("restarts for a fresh snapshot once per burst, and on replay overflow", () => {
    const { hub, sources, port, tick } = setup();
    const a = port();
    const b = port();
    hub.handle(a, { op: "open", id: 1, url: "/events" });
    sources[0]!.emit("open");
    sources[0]!.emit("snapshot", "s");
    tick(FRESH_WINDOW_MS + 1);
    hub.handle(a, { op: "open", id: 2, url: "/events", fresh: true });
    hub.handle(b, { op: "open", id: 1, url: "/events", fresh: true });
    expect(sources).toHaveLength(2);
    expect(sources[0]!.readyState).toBe(2);

    sources[1]!.emit("open");
    sources[1]!.emit("snapshot", "s");
    for (let i = 0; i <= REPLAY_MAX_FRAMES; i++) sources[1]!.emit("session_activity", "d");
    expect(sources).toHaveLength(3);
    expect(hub.connections).toBe(1);
  });

  it("restarts for a joiner when the open stream has no snapshot to replay", () => {
    const { hub, sources, port } = setup();
    const a = port();
    hub.handle(a, { op: "open", id: 1, url: "/events" });
    sources[0]!.emit("open");
    sources[0]!.emit("snapshot", "s");
    sources[0]!.emit("error"); // native retry: still CONNECTING, will resume without a snapshot
    sources[0]!.emit("open");
    sources[0]!.emit("session_activity", "d");
    hub.handle(port(), { op: "open", id: 1, url: "/events" });
    expect(sources).toHaveLength(2);
    expect(frames(a.seen)).toEqual(["open", "snapshot:s", "error", "open", "session_activity:d"]);
  });

  it("reconnects a permanently failed stream on the next open", () => {
    const { hub, sources, port } = setup();
    const a = port();
    hub.handle(a, { op: "open", id: 1, url: "/workspaces/w/pane/stream" });
    sources[0]!.readyState = 2;
    sources[0]!.emit("error");
    expect(frames(a.seen)).toEqual(["error"]);
    hub.handle(a, { op: "open", id: 1, url: "/workspaces/w/pane/stream" });
    expect(sources).toHaveLength(2);
    expect(hub.connections).toBe(1);
  });

  it("keys a stream by everything but the resume id", () => {
    expect(streamKey("/events?last_event_id=3")).toBe("/events");
    expect(streamKey("/w/x/fleet/stream?root=a&last_event_id=3")).toBe("/w/x/fleet/stream?root=a");
  });
});
