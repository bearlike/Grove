import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MUX_EVENT, MUX_RETRY_MS, MuxClient, isEventStreamPath, takeSseFrames, type MuxFrame, type MuxRequest, type MuxTransport } from "@/lib/grove/api/sse-mux";

class FakeTransport implements MuxTransport {
  readyState = 0;
  private listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close(): void {
    this.readyState = 2;
  }
  emit(type: string, data = ""): void {
    if (type === "open") this.readyState = 1;
    for (const listener of this.listeners.get(type) ?? []) listener({ data } as MessageEvent<string>);
  }
  frame(frame: MuxFrame): void {
    this.emit(MUX_EVENT, JSON.stringify(frame));
  }
}

function setup() {
  const transports: FakeTransport[] = [];
  const posts: MuxRequest[] = [];
  let sid = 0;
  const client = new MuxClient(
    "/api/grove",
    (url) => {
      const transport = new FakeTransport(url);
      transports.push(transport);
      return transport;
    },
    async (request) => {
      posts.push(request);
      return true;
    },
    () => `sid-${++sid}`,
  );
  const listen = (url: string) => {
    const seen: string[] = [];
    const source = client.open(url);
    source.addEventListener("open", () => seen.push("open"));
    source.addEventListener("error", () => seen.push(`error:${source.readyState}`));
    for (const name of ["snapshot", "live_pulse"]) source.addEventListener(name, (event) => seen.push(`${name}:${event.data}:${event.lastEventId}`));
    return { source, seen };
  };
  return { client, transports, posts, listen };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("MuxClient", () => {
  it("carries every stream on one connection and subscribes only once it is open", () => {
    const { transports, posts, listen } = setup();
    const events = listen("/api/grove/events");
    const pulse = listen("/api/grove/workspaces/w/live");
    expect(transports.map((t) => t.url)).toEqual(["/api/grove/mux?sid=sid-1"]);
    expect(posts).toEqual([]);

    transports[0]!.emit("open");
    expect(posts).toEqual([
      { sid: "sid-1", op: "open", key: "1", path: "/events" },
      { sid: "sid-1", op: "open", key: "2", path: "/workspaces/w/live" },
    ]);
    listen("/api/grove/workspaces/w/fleet/stream?root=s");
    expect(transports).toHaveLength(1);
    expect(posts[2]).toEqual({ sid: "sid-1", op: "open", key: "3", path: "/workspaces/w/fleet/stream?root=s" });

    transports[0]!.frame({ k: "1", e: "@open" });
    transports[0]!.frame({ k: "1", e: "snapshot", d: "S", i: "7" });
    transports[0]!.frame({ k: "2", e: "live_pulse", d: "P" });
    expect(events.seen).toEqual(["open", "snapshot:S:7"]);
    expect(pulse.seen).toEqual(["live_pulse:P:"]);
    expect(events.source.readyState).toBe(1);
  });

  it("asks for every stream again after the connection drops and comes back", () => {
    const { transports, posts, listen } = setup();
    const events = listen("/api/grove/events");
    transports[0]!.emit("open");
    transports[0]!.frame({ k: "1", e: "@open" });
    transports[0]!.readyState = 0;
    transports[0]!.emit("error");
    expect(events.seen).toEqual(["open", "error:0"]);
    transports[0]!.emit("open");
    expect(posts.filter((p) => p.op === "open")).toHaveLength(2);
  });

  it("retries a dropped stream, and treats the daemon's 4xx as final", async () => {
    const { transports, posts, listen } = setup();
    const dropped = listen("/api/grove/events");
    const gone = listen("/api/grove/workspaces/killed/pane/stream");
    transports[0]!.emit("open");
    transports[0]!.frame({ k: "1", e: "@error", d: "0" });
    transports[0]!.frame({ k: "2", e: "@error", d: "404" });
    expect(dropped.seen).toEqual(["error:0"]);
    expect(gone.seen).toEqual(["error:2"]);

    await vi.advanceTimersByTimeAsync(MUX_RETRY_MS);
    expect(posts.filter((p) => p.op === "open").map((p) => p.key)).toEqual(["1", "2", "1"]);
  });

  it("holds no connection once the last stream is released, and opens a new one on demand", () => {
    const { transports, posts, listen } = setup();
    const a = listen("/api/grove/events");
    const b = listen("/api/grove/workspaces/w/live");
    transports[0]!.emit("open");
    a.source.close();
    expect(posts.at(-1)).toEqual({ sid: "sid-1", op: "close", key: "1" });
    expect(transports[0]!.readyState).toBe(1);
    b.source.close();
    expect(transports[0]!.readyState).toBe(2);

    listen("/api/grove/events");
    expect(transports.map((t) => t.url)).toEqual(["/api/grove/mux?sid=sid-1", "/api/grove/mux?sid=sid-2"]);
  });

  it("only carries the BFF's own paths", () => {
    const { client } = setup();
    expect(client.carries("/api/grove/events")).toBe(true);
    expect(client.carries("/api/public/token/events")).toBe(false);
  });
});

describe("takeSseFrames", () => {
  it("returns whole frames and keeps the unfinished tail", () => {
    const first = takeSseFrames('id: 4\nevent: snapshot\ndata: {"a":1}\n\n: keepalive\n\nevent: heartbeat\ndata: {}\n\nevent: sess');
    expect(first.frames).toEqual([
      { event: "snapshot", data: '{"a":1}', id: "4" },
      { event: "heartbeat", data: "{}" },
    ]);
    expect(takeSseFrames(`${first.rest}ion_activity\ndata: x\n\n`)).toEqual({ frames: [{ event: "session_activity", data: "x" }], rest: "" });
  });
});

describe("isEventStreamPath", () => {
  it("admits the four SSE routes and nothing else", () => {
    for (const path of [["events"], ["workspaces", "w", "live"], ["workspaces", "w", "pane", "stream"], ["workspaces", "w", "fleet", "stream"]]) {
      expect(isEventStreamPath(path)).toBe(true);
    }
    for (const path of [["activity"], ["workspaces", "w"], ["workspaces", "w", "peek"], ["workspaces", "w", "pane"], ["auth", "sessions", "me"], ["events", "x"]]) {
      expect(isEventStreamPath(path)).toBe(false);
    }
  });
});
