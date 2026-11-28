import type { DashboardEvent, LivePulseView } from "./types";
import type { SubagentFleetData } from "./fleet";
import { STREAM_EVENT_NAMES, type HubMessage, type HubRequest } from "./sse-hub";

export type GroveStreamEvent = DashboardEvent | { kind: "fleet_snapshot"; fleet: SubagentFleetData };

/** One `live_pulse` frame from `/workspaces/{id}/live`: the bare pulse, no envelope. */
export type LivePulseEvent = LivePulseView;

export type EventStream = {
  close(): void;
};

export type EventStreamHandlers<T = DashboardEvent> = {
  onEvent(event: T, lastEventId: string): void;
  onOpen?(): void;
  onError?(): void;
};

export type EventStreamOptions = {
  /** Ask for a new snapshot from the daemon, not the shared stream's replay. */
  fresh?: boolean;
};

/** Captured at load so a later patch (the onboarding demo's) is detectable. */
const NativeEventSource = typeof EventSource === "undefined" ? undefined : EventSource;

/**
 * Subscribe to a cookie-authenticated Grove SSE endpoint.
 *
 * Goes through the shared stream hub (see `sse-hub.ts` for why) wherever a
 * SharedWorker exists; elsewhere, or while the onboarding demo has patched
 * `EventSource`, it opens its own connection exactly as before.
 */
export function subscribeToEventStream<T = DashboardEvent>(
  url: string,
  handlers: EventStreamHandlers<T>,
  options: EventStreamOptions = {},
): EventStream | null {
  if (typeof EventSource === "undefined") return null;
  const receive = (data: string, lastEventId: string): void => {
    try {
      handlers.onEvent(JSON.parse(data) as T, lastEventId);
    } catch {
      // A malformed upstream frame must not terminate a healthy stream.
    }
  };
  const hub = EventSource === NativeEventSource ? sharedHub() : null;
  return hub ? hub.subscribe(url, handlers, receive, options.fresh ?? false) : direct(url, handlers, receive);
}

function direct<T>(url: string, handlers: EventStreamHandlers<T>, receive: (data: string, id: string) => void): EventStream {
  const source = new EventSource(url);
  for (const name of STREAM_EVENT_NAMES) {
    source.addEventListener(name, ((event: MessageEvent<string>) => receive(event.data, event.lastEventId)) as EventListener);
  }
  source.onopen = (): void => handlers.onOpen?.();
  source.onerror = (): void => handlers.onError?.();
  return source;
}

type Entry = {
  url: string;
  handlers: EventStreamHandlers<never>;
  receive: (data: string, id: string) => void;
};

/**
 * This tab's end of the hub. A hidden tab releases its streams so it holds
 * no connection at all, and takes them back (with a replay) when shown.
 */
class HubClient {
  private nextId = 1;
  private readonly entries = new Map<number, Entry>();

  constructor(private readonly port: MessagePort) {
    port.onmessage = (event: MessageEvent<HubMessage>) => {
      const message = event.data;
      const entry = this.entries.get(message.id);
      if (!entry) return;
      if (message.type === "event") entry.receive(message.data, message.lastEventId);
      else if (message.type === "open") entry.handlers.onOpen?.();
      else entry.handlers.onError?.();
    };
    port.start();
    document.addEventListener("visibilitychange", () => {
      for (const [id, entry] of this.entries) {
        if (document.hidden) this.post({ op: "close", id });
        else this.post({ op: "open", id, url: entry.url });
      }
    });
    window.addEventListener("pagehide", () => this.post({ op: "bye" }));
    window.addEventListener("pageshow", (event) => {
      // Back/forward cache: the page comes back with its entries but the hub forgot them.
      if (event.persisted && !document.hidden) for (const [id, entry] of this.entries) this.post({ op: "open", id, url: entry.url });
    });
  }

  subscribe<T>(url: string, handlers: EventStreamHandlers<T>, receive: (data: string, id: string) => void, fresh: boolean): EventStream {
    const id = this.nextId++;
    this.entries.set(id, { url, handlers: handlers as EventStreamHandlers<never>, receive });
    if (!document.hidden) this.post({ op: "open", id, url, fresh });
    return {
      close: () => {
        if (this.entries.delete(id)) this.post({ op: "close", id });
      },
    };
  }

  private post(request: HubRequest): void {
    this.port.postMessage(request);
  }
}

let client: HubClient | null | undefined;

function sharedHub(): HubClient | null {
  if (client !== undefined) return client;
  try {
    const worker = new SharedWorker(new URL("./sse-worker.ts", import.meta.url), { type: "module", name: "grove-streams" });
    client = new HubClient(worker.port);
  } catch {
    client = null; // No SharedWorker (e.g. Android Chrome): per-tab connections, as before.
  }
  return client;
}
