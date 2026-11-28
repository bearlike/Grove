import { NextRequest, NextResponse } from "next/server";
import { isAuthOk, resolveAuth } from "@/lib/auth/with-auth";
import { MUX_EVENT, isEventStreamPath, takeSseFrames, type MuxFrame, type MuxRequest } from "@/lib/grove/api/sse-mux";

/**
 * Every daemon stream a browser wants, relayed down ONE response.
 * `lib/grove/api/sse-mux.ts` says why; this is the server half.
 *
 * GET holds the response open and owns the browser's subscriptions. POST adds
 * or removes one. The table lives in this module because one Node process
 * serves the app; a browser whose connection drops is forgotten, and its
 * client asks for everything again when it reconnects.
 */
const daemonUrl = process.env.GROVE_DAEMON_URL ?? "http://127.0.0.1:7421";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** One browser cannot hold more daemon streams than this. */
const MAX_STREAMS = 64;
/** A browser this far behind is dropped; it reconnects and gets fresh snapshots. */
const MAX_BUFFERED_BYTES = 8_000_000;
const SID = /^[A-Za-z0-9_-]{16,64}$/;
const KEY = /^[0-9]{1,12}$/;

type Session = {
  token: string;
  controller: ReadableStreamDefaultController<Uint8Array>;
  upstreams: Map<string, AbortController>;
};

const sessions = new Map<string, Session>();
const encoder = new TextEncoder();

export async function GET(request: NextRequest): Promise<Response> {
  const auth = await resolveAuth(request);
  if (!isAuthOk(auth)) return auth;
  const sid = request.nextUrl.searchParams.get("sid") ?? "";
  if (!SID.test(sid)) return refuse(400, "bad_sid");
  drop(sid);
  const body = new ReadableStream<Uint8Array>(
    {
      start(controller) {
        sessions.set(sid, { token: auth.daemonToken, controller, upstreams: new Map() });
        // Flushes the headers, so the client's `open` fires before any stream exists.
        controller.enqueue(encoder.encode(": ready\n\n"));
      },
      cancel() {
        drop(sid);
      },
    },
    new ByteLengthQueuingStrategy({ highWaterMark: 1_000_000 }),
  );
  request.signal.addEventListener("abort", () => drop(sid));
  return new Response(body, { headers: { "content-type": "text/event-stream; charset=utf-8", "cache-control": "no-cache, no-transform", "x-accel-buffering": "no", connection: "keep-alive" } });
}

export async function POST(request: NextRequest): Promise<Response> {
  const auth = await resolveAuth(request);
  if (!isAuthOk(auth)) return auth;
  let body: Partial<MuxRequest>;
  try { body = (await request.json()) as Partial<MuxRequest>; } catch { return refuse(400, "bad_json"); }
  const session = sessions.get(String(body.sid ?? ""));
  // Another principal's connection is indistinguishable from none.
  if (!session || session.token !== auth.daemonToken) return refuse(404, "no_such_connection");
  const key = String(body.key ?? "");
  if (!KEY.test(key)) return refuse(400, "bad_key");
  if (body.op === "close") {
    session.upstreams.get(key)?.abort();
    session.upstreams.delete(key);
    return new Response(null, { status: 204 });
  }
  const target = streamTarget(body.path);
  if (body.op !== "open" || target === null) return refuse(400, "not_a_stream");
  if (!session.upstreams.has(key) && session.upstreams.size >= MAX_STREAMS) return refuse(429, "too_many_streams");
  void pump(session, key, target);
  return new Response(null, { status: 204 });
}

/** `path` as a daemon URL path, or null unless it names one of the SSE routes. */
function streamTarget(path: unknown): string | null {
  if (typeof path !== "string" || !path.startsWith("/")) return null;
  const url = new URL(path, "http://mux.invalid");
  const parts = url.pathname.split("/").filter(Boolean);
  // The route names are plain ASCII, so the allowlist reads the segments as sent.
  return isEventStreamPath(parts) ? `${parts.join("/")}${url.search}` : null;
}

async function pump(session: Session, key: string, target: string): Promise<void> {
  session.upstreams.get(key)?.abort();
  const abort = new AbortController();
  session.upstreams.set(key, abort);
  const ended = (status: number): void => {
    if (!abort.signal.aborted) emit(session, { k: key, e: "@error", d: String(status) });
  };
  try {
    const response = await fetch(`${daemonUrl}/${target}`, {
      headers: { accept: "text/event-stream", authorization: `Bearer ${session.token}` },
      cache: "no-store",
      signal: abort.signal,
    });
    if (!response.ok || !response.body) return ended(response.status || 502);
    emit(session, { k: key, e: "@open" });
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const taken = takeSseFrames(buffer + value);
      buffer = taken.rest;
      for (const frame of taken.frames) emit(session, { k: key, e: frame.event, d: frame.data, ...(frame.id === undefined ? {} : { i: frame.id }) });
    }
    ended(0);
  } catch {
    ended(0);
  } finally {
    if (session.upstreams.get(key) === abort) session.upstreams.delete(key);
  }
}

function emit(session: Session, frame: MuxFrame): void {
  try {
    session.controller.enqueue(encoder.encode(`event: ${MUX_EVENT}\ndata: ${JSON.stringify(frame)}\n\n`));
    if ((session.controller.desiredSize ?? 0) < -MAX_BUFFERED_BYTES) close(session);
  } catch {
    close(session); // The response is already gone.
  }
}

function drop(sid: string): void {
  const session = sessions.get(sid);
  if (session) close(session);
}

function close(session: Session): void {
  for (const [sid, held] of sessions) if (held === session) sessions.delete(sid);
  for (const upstream of session.upstreams.values()) upstream.abort();
  session.upstreams.clear();
  try { session.controller.close(); } catch { /* already closed */ }
}

function refuse(status: number, error: string): NextResponse {
  return NextResponse.json({ detail: { error, message: error } }, { status });
}
