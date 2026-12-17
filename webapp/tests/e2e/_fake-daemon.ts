import express from "express";
import type { Server } from "node:http";
import { createHash, randomUUID } from "node:crypto";

// The transcript fixture is shared with the unit suite — one captured
// transcript, so the two layers can never disagree about the wire shape.
import { TRANSCRIPT_TURNS } from "../fixtures/turns";
import {
  FIXTURE_ACTIVITY,
  FIXTURE_AGENTS,
  FIXTURE_BRANCHES,
  FIXTURE_CONTROLS,
  FIXTURE_HISTORY,
  FIXTURE_INBOX_THREADS,
  FIXTURE_MAILBOX_DIRECTORY,
  FIXTURE_MODELS,
  FIXTURE_PEEK,
  FIXTURE_PHASE,
  FIXTURE_SUBAGENT_FLEET,
  FIXTURE_WATCHES,
  FIXTURE_WORKSPACE_ACTIVITY,
  FIXTURE_PROVISION,
  FIXTURE_SESSIONS,
  FIXTURE_TODO,
  FIXTURE_USAGE,
  FIXTURE_WORKSPACES,
} from "./_fixtures";

/**
 * A hermetic stand-in for the Grove daemon, covering exactly the routes
 * webapp's five surfaces call (see `lib/grove/api/client.ts`).
 *
 * It BEARER-GATES every data route, so the suite pins the whole
 * cookie → BFF → bearer chain rather than just page rendering. Pairing
 * auto-approves: the first poll consumes and mints the deterministic token,
 * which is what lets `auth.setup.ts` run unattended.
 *
 * Deliberately a ROUTE SMOKE harness, not a full daemon. Anything testable as
 * a pure function belongs in `tests/unit`.
 */

/** Deterministic bearer minted on every pair consume. */
export const FAKE_DAEMON_TOKEN = "webapp-fake-daemon-token";

export function startFakeDaemon(port: number): Promise<Server> {
  return new Promise((resolve) => {
    const app = express();
    app.use(express.json());

    // Mirrors the daemon's auth contract: the pairing handshake and health are
    // the only unauthenticated entry points.
    const challenges = new Set<string>();
    const isOpen = (path: string): boolean =>
      path === "/healthz" ||
      path === "/openapi.json" ||
      path.startsWith("/auth/pair");

    app.use((req, res, next) => {
      if (
        isOpen(req.path) ||
        req.headers.authorization === `Bearer ${FAKE_DAEMON_TOKEN}`
      ) {
        next();
        return;
      }
      res
        .status(401)
        .json({
          detail: { error: "auth_invalid", message: "missing or bad bearer" },
        });
    });

    app.post("/auth/pair", (req, res) => {
      const id = randomUUID();
      challenges.add(id);
      res.json({
        challenge_id: id,
        label: String(req.body?.label ?? "browser"),
        code: "FAKE-42",
        created_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 300_000).toISOString(),
        state: "pending",
      });
    });

    app.get("/auth/pair/:id", (req, res) => {
      // Auto-approve: consume on the first poll. Like the real daemon, a
      // resolved or unknown challenge polls as pair_not_found.
      if (!challenges.delete(req.params.id)) {
        res
          .status(404)
          .json({
            detail: {
              error: "pair_not_found",
              message: "unknown or resolved challenge",
            },
          });
        return;
      }
      res.json({
        challenge_id: req.params.id,
        state: "consumed",
        token: FAKE_DAEMON_TOKEN,
        expires_at: new Date(Date.now() + 30 * 24 * 3600_000).toISOString(),
      });
    });

    app.get("/auth/sessions/me", (_req, res) => {
      res.json({
        session_id: "fake-session",
        label: "playwright-e2e",
        created_at: new Date().toISOString(),
      });
    });

    app.get("/healthz", (_req, res) =>
      res.json({ status: "ok", version: "0.0.0-fake", uptime_seconds: 42 }),
    );
    app.get("/whoami", (_req, res) =>
      res.json({ user: "tester", host: "fake-host" }),
    );

    app.get("/sidebar/pins", (_req, res) => res.json([]));
    app.get("/notes/:id", (_req, res) => res.json([]));
    app.get("/workspaces", (_req, res) => res.json(FIXTURE_WORKSPACES));
    app.get("/workspaces/:id", (req, res) => {
      // The diagram fixture id has to resolve here too: `/w/[id]`'s
      // `generateMetadata` fetches the record before the page renders, so a
      // 404 would fail the route rather than the assertion under test.
      if (req.params.id === "diagram-workspace") {
        res.json({
          ...FIXTURE_WORKSPACES[0],
          id: "diagram-workspace",
          diagram: diagramDescriptor,
        });
        return;
      }
      const workspace = FIXTURE_WORKSPACES.find((w) => w.id === req.params.id);
      if (!workspace) {
        res
          .status(404)
          .json({
            detail: { error: "workspace_not_found", message: req.params.id },
          });
        return;
      }
      res.json(workspace);
    });

    /**
     * A diagram descriptor is served for ONE id only.
     *
     * The Diagram tab is the first conditional member of the work-panel census,
     * so serving it on the shared fixture would change every other spec's strip
     * and quietly make "the tab appears" untestable — a case that passes because
     * the tab is always there proves nothing about the condition.
     */
    const DIAGRAM_WORKSPACE = "diagram-workspace";
    const diagramDescriptor = {
      path: "docs/flow.drawio",
      session_id: "a".repeat(32),
      mode: "active" as "active" | "read_only",
    };
    let diagramXml =
      '<mxfile><diagram id="p1" name="Page 1"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel></diagram></mxfile>';
    const diagramHash = () =>
      createHash("sha256").update(diagramXml).digest("hex");
    let diagramRevision = diagramHash();

    app.get("/workspaces/:id/activity", (_req, res) =>
      res.json(FIXTURE_WORKSPACE_ACTIVITY),
    );
    app.get("/mailboxes/contacts", (_req, res) =>
      res.json(FIXTURE_MAILBOX_DIRECTORY),
    );

    // In-memory inbox state cloned per fake daemon instance so tests can mutate safely.
    const inboxThreads = structuredClone(FIXTURE_INBOX_THREADS);
    let inboxSeq = 1;
    const inboxSender = { user_id: "usr_00000000000000000000000000000001" };
    const inboxUnread = () =>
      inboxThreads.filter((t) => !t.conversation.archived && t.conversation.incoming > 0 && t.conversation.unread > 0).length;

    app.get("/mailboxes/inbox", (req, res) => {
      const view = String(req.query.view ?? "inbox");
      const label = typeof req.query.label === "string" ? req.query.label : null;
      const ws = typeof req.query.workspace === "string" ? req.query.workspace : null;
      const q = typeof req.query.q === "string" ? req.query.q.toLowerCase() : null;
      const unreadOnly = req.query.unread === "true";
      const filesOnly = req.query.files === "true";
      const conversations = inboxThreads
        .filter((t) => {
          const c = t.conversation;
          if (view === "inbox" && (c.archived || c.incoming === 0)) return false;
          if (view === "sent" && !(t.messages ?? []).some((m) => m.direction === "out")) return false;
          if (label && !(c.labels ?? []).includes(label)) return false;
          if (ws && c.workspace.workspace_id !== ws) return false;
          if (unreadOnly && c.unread === 0) return false;
          if (filesOnly && c.files === 0) return false;
          if (q && !`${c.subject} ${c.preview} ${c.workspace_title}`.toLowerCase().includes(q)) return false;
          return true;
        })
        .map((t) => t.conversation)
        .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.last_at.localeCompare(a.last_at));
      res.json({ unread: inboxUnread(), conversations, next_cursor: null });
    });

    app.patch("/mailboxes/inbox", (req, res) => {
      const ids = new Set<string>(Array.isArray(req.body?.thread_ids) ? req.body.thread_ids : []);
      const now = new Date().toISOString();
      for (const t of inboxThreads) {
        if (!ids.has(t.conversation.thread_id)) continue;
        const c = t.conversation;
        const msgs = t.messages ?? [];
        if (typeof req.body.pinned === "boolean") c.pinned = req.body.pinned;
        if (typeof req.body.archived === "boolean") c.archived = req.body.archived;
        if (Array.isArray(req.body.labels)) c.labels = [...req.body.labels];
        if (req.body.read === true) {
          for (const m of msgs) {
            if (m.direction === "in" && !m.read_at) m.read_at = now;
            if (req.body.read_through && m.id === req.body.read_through) break;
          }
          c.unread = msgs.filter((m) => m.direction === "in" && !m.read_at).length;
        } else if (req.body.read === false && c.incoming > 0) {
          const latestIn = [...msgs].reverse().find((m) => m.direction === "in");
          if (latestIn) latestIn.read_at = null;
          c.unread = Math.max(c.unread, 1);
        }
      }
      res.json({ unread: inboxUnread() });
    });

    app.post("/mailboxes/inbox/messages", (req, res) => {
      const id = `mbx_${++inboxSeq}`;
      const now = new Date().toISOString();
      const recipient = req.body?.recipient ?? { workspace_id: FIXTURE_WORKSPACES[0]!.id, agent: "" };
      const body = String(req.body?.body ?? "");
      const subject = String(req.body?.subject ?? "");
      const title = FIXTURE_WORKSPACES.find((w) => w.id === recipient.workspace_id)?.title ?? recipient.workspace_id;
      inboxThreads.unshift({
        conversation: {
          thread_id: id,
          workspace: recipient,
          workspace_title: title,
          subject,
          labels: [],
          pinned: false,
          archived: false,
          messages: 1,
          incoming: 0,
          unread: 0,
          files: 0,
          last_direction: "out",
          last_is_reply: false,
          preview: body.slice(0, 120),
          last_at: now,
        },
        messages: [{ id, in_reply_to: null, direction: "out", body, inbox: null, files: [], answered_by: null, created_at: now, read_at: null }],
      });
      res.json({ message_id: id, sender: inboxSender, recipient, stage: "delivered", reason: null, detail: null, created_at: now, files: [] });
    });

    app.get("/mailboxes/inbox/:threadId", (req, res) => {
      const thread = inboxThreads.find((t) => t.conversation.thread_id === req.params.threadId);
      if (!thread) {
        res.status(404).json({ detail: { error: "not_found", message: req.params.threadId } });
        return;
      }
      res.json(thread);
    });

    app.post("/mailboxes/inbox/:threadId/reply", (req, res) => {
      const thread = inboxThreads.find((t) => t.conversation.thread_id === req.params.threadId);
      if (!thread) {
        res.status(404).json({ detail: { error: "not_found", message: req.params.threadId } });
        return;
      }
      const id = `mbx_${++inboxSeq}`;
      const now = new Date().toISOString();
      const msgs = (thread.messages ??= []);
      const body = typeof req.body?.body === "string" ? req.body.body : "";
      const answers = Array.isArray(req.body?.answers) ? req.body.answers : [];
      const questionId = typeof req.body?.question_id === "string" ? req.body.question_id : null;
      if (questionId && answers.length > 0) {
        const target = msgs.find((m) => m.id === questionId);
        if (target) target.answered_by = id;
      }
      msgs.push({
        id,
        in_reply_to: questionId ?? msgs.at(-1)?.id ?? thread.conversation.thread_id,
        direction: "out",
        body,
        inbox: answers.length > 0 ? { schema_version: 1, answers } : null,
        files: [],
        answered_by: null,
        created_at: now,
        read_at: null,
      });
      thread.conversation.messages = msgs.length;
      thread.conversation.last_direction = "out";
      thread.conversation.last_is_reply = true;
      thread.conversation.preview = (body || "Answered").slice(0, 120);
      thread.conversation.last_at = now;
      res.json({ message_id: id, sender: inboxSender, recipient: thread.conversation.workspace, stage: "delivered", reason: null, detail: null, created_at: now, files: [] });
    });
    app.get("/watches", (_req, res) => res.json(FIXTURE_WATCHES));
    app.get("/workspaces/:id/fleet", (_req, res) =>
      res.json(FIXTURE_SUBAGENT_FLEET),
    );
    app.get("/workspaces/:id/history", (_req, res) => res.json(FIXTURE_HISTORY));
    app.get("/workspaces/:id/fleet/stream", (_req, res) => {
      res.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-cache, no-transform",
        connection: "keep-alive",
      });
      // A comment flushes the headers without fabricating a fleet event.
      res.write(": connected\n\n");
    });

    app.get("/workspaces/:id/peek", (req, res) => {
      if (req.params.id !== DIAGRAM_WORKSPACE) {
        res.json(FIXTURE_PEEK);
        return;
      }
      res.json({
        ...FIXTURE_PEEK,
        state: {
          ...FIXTURE_PEEK.state,
          id: DIAGRAM_WORKSPACE,
          diagram: diagramDescriptor,
        },
      });
    });

    app.get("/workspaces/:id/diagram", (req, res) => {
      if (req.params.id !== DIAGRAM_WORKSPACE) {
        res
          .status(404)
          .json({
            detail: { error: "diagram_unavailable", message: "No diagram" },
          });
        return;
      }
      res.json({
        diagram: diagramDescriptor,
        revision: diagramRevision,
        xml: diagramXml,
      });
    });
    /**
     * Conditional by construction, exactly like the daemon: a stale
     * `expected_revision` writes nothing and answers 409. The suite's whole
     * interest in this route is that refusal.
     */
    app.put("/workspaces/:id/diagram", (req, res) => {
      if (
        req.params.id !== DIAGRAM_WORKSPACE ||
        diagramDescriptor.mode !== "active" ||
        req.body?.session_id !== diagramDescriptor.session_id
      ) {
        res
          .status(409)
          .json({
            detail: { error: "diagram_conflict", message: "stale session" },
          });
        return;
      }
      if (req.body?.expected_revision !== diagramRevision) {
        res
          .status(409)
          .json({
            detail: { error: "diagram_conflict", message: "stale revision" },
          });
        return;
      }
      diagramXml = String(req.body.xml);
      diagramRevision = diagramHash();
      res.json({
        diagram: diagramDescriptor,
        revision: diagramRevision,
        xml: diagramXml,
      });
    });
    app.post("/workspaces/:id/diagram/stop", (req, res) => {
      if (
        req.body?.session_id !== diagramDescriptor.session_id ||
        req.body?.expected_revision !== diagramRevision
      ) {
        res
          .status(409)
          .json({
            detail: { error: "diagram_conflict", message: "stale stop" },
          });
        return;
      }
      diagramDescriptor.mode = "read_only";
      res.json({
        diagram: diagramDescriptor,
        revision: diagramRevision,
        xml: diagramXml,
      });
    });
    // The fake holds exactly the revision-bound first-page result the browser
    // uploads. It proves the complete iframe → BFF → daemon path without
    // pretending an image says anything about the diagram's correctness.
    let diagramPreview: {
      session_id: string;
      revision: string;
      content_base64: string;
    } | null = null;
    app.post("/workspaces/:id/diagram/preview", (req, res) => {
      if (
        req.params.id !== DIAGRAM_WORKSPACE ||
        req.body?.session_id !== diagramDescriptor.session_id ||
        req.body?.expected_revision !== diagramRevision ||
        typeof req.body?.content_base64 !== "string"
      ) {
        res
          .status(409)
          .json({
            detail: { error: "diagram_conflict", message: "stale preview" },
          });
        return;
      }
      diagramPreview = {
        session_id: req.body.session_id,
        revision: req.body.expected_revision,
        content_base64: req.body.content_base64,
      };
      res.json({ ...diagramPreview, page_index: 0, mime_type: "image/png" });
    });
    app.get("/workspaces/:id/diagram/preview", (req, res) => {
      if (req.params.id !== DIAGRAM_WORKSPACE || diagramPreview === null) {
        res
          .status(404)
          .json({
            detail: {
              error: "diagram_unavailable",
              message: "Preview pending",
            },
          });
        return;
      }
      res.json({ ...diagramPreview, page_index: 0, mime_type: "image/png" });
    });
    app.get("/workspaces/:id/commits", (_req, res) =>
      res.json(FIXTURE_PEEK.recent_commits),
    );
    app.get("/workspaces/:id/todo", (_req, res) => res.json(FIXTURE_TODO));
    app.get("/workspaces/:id/phase", (_req, res) => res.json(FIXTURE_PHASE));
    app.get("/workspaces/:id/controls", (_req, res) =>
      res.json(FIXTURE_CONTROLS),
    );
    app.get("/workspaces/:id/provision", (_req, res) =>
      res.json(FIXTURE_PROVISION),
    );
    app.get("/workspaces/:id/pane", (_req, res) =>
      res.json({
        ansi: FIXTURE_PEEK.agent_snapshot,
        captured_at: new Date().toISOString(),
      }),
    );
    app.post("/workspaces/:id/keys", (req, res) => {
      const key = req.body?.key;
      if (
        ![
          "C-c",
          "Up",
          "Down",
          "Left",
          "Right",
          "Enter",
          "Tab",
          "Escape",
        ].includes(key)
      ) {
        res
          .status(422)
          .json({
            detail: { error: "validation_error", message: "key: invalid" },
          });
        return;
      }
      res.status(204).end();
    });

    app.get("/activity", (_req, res) => res.json(FIXTURE_ACTIVITY));
    app.get("/sessions", (_req, res) => res.json(FIXTURE_SESSIONS));

    /**
     * `/turns` answers a WINDOW, never a bare array.
     *
     * The turns fixture is the turn LIST; the route has to wrap it in the
     * `SessionDetailView` envelope the daemon actually sends. Serving the array
     * raw made `turns.data.turns` undefined, and the workspace surface reads
     * `turns.data?.turns.length` — an optional chain that guards `data` but not
     * `turns` — so the whole page died with "Cannot read properties of
     * undefined (reading 'length')" and rendered nothing.
     */
    const turnWindow = (sessionId: string) => ({
      session:
        FIXTURE_SESSIONS.find((s) => s.session_id === sessionId) ??
        FIXTURE_SESSIONS[0],
      turns: TRANSCRIPT_TURNS,
      total_turns: TRANSCRIPT_TURNS.length,
      first_turn_index: 0,
      incremental: false,
    });
    app.get("/sessions/:sessionId/turns", (req, res) =>
      res.json(turnWindow(req.params.sessionId)),
    );
    app.get("/workspaces/:id/sessions", (_req, res) =>
      res.json(FIXTURE_SESSIONS),
    );
    app.get("/workspaces/:id/sessions/:sessionId/turns", (req, res) =>
      res.json(turnWindow(req.params.sessionId)),
    );

    // Routes the workspace and composer surfaces call on mount. Absent, each
    // 404s into a console error, which the route smoke asserts against — so a
    // missing route here reads as a product defect.
    app.get("/workspaces/:id/queue", (_req, res) =>
      res.json({ messages: [], supported: true }),
    );
    app.get("/workspaces/:id/panels", (_req, res) => res.json([]));
    app.get("/tickets/providers", (_req, res) => res.json([]));
    app.get("/defaults", (_req, res) =>
      res.json({
        agent: null,
        runtime: "host",
        brief: false,
        model: null,
        branch_mode: "auto",
        base_ref: null,
        skip_init: false,
        agent_cwds: [],
        agent_cwd: null,
      }),
    );
    // The runtime pill lists this node's runtimes from here; without it the
    // pill offers nothing to pick. Host and a Dev Container, both checked.
    app.get("/launch/options", (_req, res) =>
      res.json({
        runtimes: [
          { id: "host", kind: "host", driver: null, driver_label: null, node: null, workspace_target: true, status: "ready", reason: null, setup: null },
          { id: "container", kind: "container", driver: null, driver_label: null, node: null, workspace_target: true, status: "ready", reason: null, setup: null },
        ],
      }),
    );

    app.get("/usage/summary", (_req, res) => res.json(FIXTURE_USAGE.summary));
    app.get("/usage/activity", (_req, res) => res.json(FIXTURE_USAGE.activity));
    app.get("/usage/quotas", (_req, res) => res.json(FIXTURE_USAGE.quotas));
    app.get("/usage/sessions", (_req, res) => res.json(FIXTURE_USAGE.sessions));
    app.get("/usage/breakdowns", (_req, res) =>
      res.json(FIXTURE_USAGE.breakdowns),
    );
    app.get("/usage/findings", (_req, res) => res.json(FIXTURE_USAGE.findings));

    // Both are ARRAYS on the wire. An object here throws `.map is not a
    // function` inside the create dialog — which is how this was found.
    app.get("/agents", (_req, res) => res.json(FIXTURE_AGENTS));
    app.get("/branches", (_req, res) => res.json(FIXTURE_BRANCHES));

    // `useModels` (ModelPill, the create dialog, the workspace composer) calls
    // this unconditionally once a repo is chosen. Its absence here — not a 404
    // response but a route that was never registered — left `catalog.data`
    // permanently empty and `ModelSelectorItem`'s active row pinned on
    // "Custom…" for every e2e run, regardless of which agent was selected.
    app.get("/models", (_req, res) => res.json(FIXTURE_MODELS));

    // An SSE endpoint that stays OPEN and silent. Closing it would make every
    // page's stream hook flip to its error path and mask a real regression.
    app.get("/events", (_req, res) => {
      res.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-cache, no-transform",
        connection: "keep-alive",
      });
      // The frame is the daemon's DashboardEvent envelope, never the bare
      // snapshot. A bare one decodes as `refetch`, which reconnects the
      // stream, so every page looped on connect and never showed a row.
      const frame = { kind: "snapshot", seq: 1, snapshot: FIXTURE_ACTIVITY };
      res.write(`id: 1\nevent: snapshot\ndata: ${JSON.stringify(frame)}\n\n`);
    });

    // Unmodelled routes answer with the daemon's real typed envelope rather
    // than a blanket 200 — a permissive catch-all turns server regressions
    // into green tests.
    app.use((req, res) => {
      res
        .status(404)
        .json({
          detail: {
            error: "not_found",
            message: `fake daemon has no route for ${req.path}`,
          },
        });
    });

    resolve(app.listen(port, "127.0.0.1", () => undefined));
  });
}
