/// <reference lib="webworker" />
// The SharedWorker every tab's streams go through. `sse-hub.ts` shares one
// stream between tabs; `sse-mux.ts` carries all of them on one connection.
import { StreamHub, type HubPort, type HubRequest } from "./sse-hub";
import { MuxClient, type MuxRequest } from "./sse-mux";

const scope = self as unknown as SharedWorkerGlobalScope;
const BASE = "/api/grove"; // `GroveClient.basePath`, which this worker cannot import without the whole client.

const mux = new MuxClient(
  BASE,
  (url) => new EventSource(url),
  (request: MuxRequest) =>
    fetch(`${BASE}/mux`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(request) }).then(
      (response) => response.ok,
      () => false,
    ),
  // Not `randomUUID`: that needs a secure context, and Grove is often opened over plain http on a LAN.
  () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join(""),
);
const hub = new StreamHub((url) => (mux.carries(url) ? mux.open(url) : new EventSource(url)));

scope.onconnect = (event: MessageEvent) => {
  const port = event.ports[0]!;
  port.onmessage = (message: MessageEvent<HubRequest>) => hub.handle(port as HubPort, message.data);
  // Chromium fires `close` when the tab's end of the port dies (crash, kill),
  // which `pagehide` cannot cover.
  port.addEventListener("close", () => hub.handle(port as HubPort, { op: "bye" }));
  port.start();
};
