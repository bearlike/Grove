import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const { resolveAuth } = vi.hoisted(() => ({
  resolveAuth: vi.fn(async () => ({ daemonToken: "daemon-token", sessionId: "session-id", label: "Browser" })),
}));

vi.mock("@/lib/auth/with-auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/with-auth")>()),
  resolveAuth,
}));

import { GET, POST } from "@/app/api/grove/mux/route";

const originalFetch = globalThis.fetch;
const SID = "0123456789abcdef0123456789abcdef";

afterEach(() => {
  globalThis.fetch = originalFetch;
  resolveAuth.mockClear();
});

const post = (body: unknown) =>
  POST(new NextRequest("http://localhost/api/grove/mux", { method: "POST", body: JSON.stringify(body) }));

async function connect(sid = SID) {
  const abort = new AbortController();
  const response = await GET(new NextRequest(`http://localhost/api/grove/mux?sid=${sid}`, { signal: abort.signal }));
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let text = "";
  const until = async (needle: string): Promise<string> => {
    while (!text.includes(needle)) {
      const { done, value } = await reader.read();
      if (done) throw new Error(`stream ended before ${needle}; got ${text}`);
      text += value;
    }
    return text;
  };
  return { response, until, abort };
}

function daemonStream(...chunks: string[]) {
  return new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk));
        // Stays open, like a real stream.
      },
    }),
  );
}

describe("stream mux BFF", () => {
  it("relays several daemon streams down one response, tagged by key", async () => {
    const calls: string[] = [];
    globalThis.fetch = vi.fn(async (url: string, init: RequestInit) => {
      calls.push(`${url} ${(init.headers as Record<string, string>).authorization}`);
      return url.endsWith("/events")
        ? daemonStream('id: 9\nevent: snapshot\ndata: {"s":1}\n\n')
        : daemonStream('event: live_pulse\ndata: {"step":', '"x"}\n\n');
    }) as unknown as typeof fetch;
    const mux = await connect();
    expect(mux.response.headers.get("content-type")).toContain("text/event-stream");

    expect((await post({ sid: SID, op: "open", key: "1", path: "/events" })).status).toBe(204);
    expect((await post({ sid: SID, op: "open", key: "2", path: "/workspaces/w/live" })).status).toBe(204);
    const text = await mux.until('"k":"2","e":"live_pulse"');

    expect(calls).toEqual([
      "http://127.0.0.1:7421/events Bearer daemon-token",
      "http://127.0.0.1:7421/workspaces/w/live Bearer daemon-token",
    ]);
    expect(text).toContain('event: mux\ndata: {"k":"1","e":"@open"}\n\n');
    expect(text).toContain('event: mux\ndata: {"k":"1","e":"snapshot","d":"{\\"s\\":1}","i":"9"}\n\n');
    expect(text).toContain('data: {"k":"2","e":"live_pulse","d":"{\\"step\\":\\"x\\"}"}\n\n');
    mux.abort.abort();
  });

  it("reports the daemon's refusal for one stream without touching the others", async () => {
    globalThis.fetch = vi.fn(async () => new Response("gone", { status: 404 })) as unknown as typeof fetch;
    const mux = await connect();
    await post({ sid: SID, op: "open", key: "5", path: "/workspaces/killed/pane/stream" });
    expect(await mux.until("@error")).toContain('{"k":"5","e":"@error","d":"404"}');
    mux.abort.abort();
  });

  it("relays only the SSE routes, and only on the caller's own connection", async () => {
    globalThis.fetch = vi.fn(async () => daemonStream()) as unknown as typeof fetch;
    const mux = await connect();
    for (const path of ["/activity", "/workspaces/w/peek", "/auth/sessions/me", "http://elsewhere/events", "events"]) {
      expect((await post({ sid: SID, op: "open", key: "1", path })).status).toBe(400);
    }
    expect(globalThis.fetch).not.toHaveBeenCalled();
    expect((await post({ sid: "f".repeat(32), op: "open", key: "1", path: "/events" })).status).toBe(404);

    resolveAuth.mockResolvedValueOnce({ daemonToken: "someone-else", sessionId: "other", label: "Other" });
    expect((await post({ sid: SID, op: "open", key: "1", path: "/events" })).status).toBe(404);
    expect(globalThis.fetch).not.toHaveBeenCalled();
    mux.abort.abort();
  });

  it("stops every daemon stream when the browser's connection goes away", async () => {
    const signals: AbortSignal[] = [];
    globalThis.fetch = vi.fn(async (_url: string, init: RequestInit) => {
      signals.push(init.signal as AbortSignal);
      return daemonStream();
    }) as unknown as typeof fetch;
    const mux = await connect();
    await post({ sid: SID, op: "open", key: "1", path: "/events" });
    await post({ sid: SID, op: "open", key: "2", path: "/workspaces/w/live" });
    await post({ sid: SID, op: "close", key: "2" });
    expect(signals.map((s) => s.aborted)).toEqual([false, true]);
    mux.abort.abort();
    expect(signals.map((s) => s.aborted)).toEqual([true, true]);
    expect((await post({ sid: SID, op: "open", key: "3", path: "/events" })).status).toBe(404);
  });

  it("refuses a malformed connection id", async () => {
    expect((await GET(new NextRequest("http://localhost/api/grove/mux?sid=short"))).status).toBe(400);
  });
});
