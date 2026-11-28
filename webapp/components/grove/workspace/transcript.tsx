"use client";

import { useCallback, useMemo, useState } from "react";
import { AssistantRuntimeProvider } from "@assistant-ui/react";

import { TurnFeedbackContext } from "@/lib/grove/runtime/feedback";
import { DictationContext } from "@/lib/grove/runtime/speech";

import { ErrorState } from "@/components/elements/error-state";
import { findWorkspaceActivity } from "@/lib/grove/adapters";
import {
  ToolBodyProvider,
  useActivityStream,
  useSessionTurns,
  useSubagentFleet,
  useSubagentFleetStream,
  useWorkspaceQueue,
  useWorkspaceWatches,
} from "@/lib/grove/hooks";
import type { SubagentFleetData, WatchList, WorkspaceQueueView } from "@/lib/grove/api";
import type { GroveThreadState } from "@/lib/grove/runtime";
import { GroveDataParts } from "./data-parts";
import { PendingQuestion } from "./pending-question";
import { QueuePanel } from "./queue-panel";
import { SessionPicker } from "./session-picker";
import { SubagentFleetPanel } from "./subagent-fleet";
import { SubagentTranscriptDialog } from "./subagent-transcript-dialog";
import { WorkspaceComposerSurface } from "./composer";
import { Thread, type ThreadComponents } from "./thread";
import { THREAD_INSET, THREAD_WIDTH } from "./thread-width";
import { TodoPanel } from "./todo-panel";
import { SHELF } from "./shelf-pill";
import { WatchesPanel } from "./watches-panel";
import { agentExited } from "./selectors";
import { WorkingLoader } from "@/components/grove/working-loader";
import { GROVE_THREAD_COMPONENTS } from "./tool-call-part";
import { TranscriptSkeleton } from "./transcript-skeleton";
import { LiveTurnContext } from "./turn-files";

/**
 * `GROVE_THREAD_COMPONENTS`, with the vendored "How can I help you today?"
 * welcome suppressed.
 *
 * Measured on a 1,100-turn transcript: even once the react-query gate above
 * only mounts `Thread` after `turns` has genuinely resolved, `Thread`'s own
 * `isNewChatView` reads assistant-ui's INTERNAL runtime state
 * (`useAuiState`), which syncs from the external store's `messages` prop via
 * an effect — not synchronously on the mount that receives it. On a large
 * transcript that sync visibly lags: the welcome screen (and, alongside it,
 * the composer) rendered for a further ~2 s after the turns query had already
 * resolved with 1,163 real messages. `thread.isEmpty` has no such lag — it is
 * derived straight from the same `turns` data in the same render, never from
 * the runtime's own copy — so it is what decides whether the real welcome may
 * show, and the vendored one is suppressed whenever it would disagree.
 */
const SUPPRESSED_WELCOME_COMPONENTS: ThreadComponents = {
  ...GROVE_THREAD_COMPONENTS,
  Welcome: () => null,
};

/**
 * The conversation with the agent: transcript, composer, plan and live
 * questions.
 *
 * The thread state is OWNED BY THE PAGE, not by this component. The agent's
 * status and its interrupt belong in the one header row, and the page is what
 * renders that header — so lifting the hook up is what let four stacked rows
 * become one. What is left here is rendering.
 *
 * A live question is still a SIBLING of the message stream, never a message:
 * the message list keys children by position, so an interactive card at the
 * tail would remount — dropping a half-made selection — every time the
 * transcript grows under it. The plan card, by contrast, now rides INSIDE the
 * thread's viewport footer, which is stable chrome for the same reason the
 * composer is.
 *
 * THE THREE-STATE GATE. `useSessionTurns` and `useActivityStream` are read
 * here a SECOND time — `useGroveThread` (in the parent) already reads the
 * former to build `thread.runtime`, and `Workspace` already reads the latter
 * for `sessionId` — but both are `useQuery`/context reads keyed identically,
 * so this costs no extra request; it only asks the cache "have you actually
 * answered yet". Reading `thread.runtime`'s own message count cannot answer
 * that: an unresolved query and a genuinely empty one both hand back zero
 * messages, so gating on the runtime is the "no data vs. no data yet"
 * conflation this component exists to remove — the loading screen becomes
 * `Thread`'s own "How can I help you today?" welcome, WITH a composer,
 * because a thread of zero messages looks exactly like a new one. `pending` →
 * a skeleton shaped like a conversation; `error` → the same honest surface
 * `Workspace` already uses for its own query; `success` → the real thread,
 * where the empty/new-session welcome is now finally reachable ONLY once the
 * query has resolved empty for real.
 */
export function Transcript({
  workspaceId,
  sessionId,
  thread,
  narrow,
  native,
}: {
  workspaceId: string;
  sessionId: string | null;
  thread: GroveThreadState;
  /** True in split view, where the pane is a half-width column. */
  narrow: boolean;
  /** A send can revive only a native workspace. */
  native: boolean;
}) {
  // Called unconditionally, ahead of the early returns below, per the rules of
  // hooks — disabled (via `null`) rather than skipped while there is no
  // session to steer, since `enabled` is exactly what these hooks already gate
  // their fetch on.
  const queue = useWorkspaceQueue(sessionId === null ? null : workspaceId);
  // Gated like the queue: the card lives in the thread's footer, which does not
  // exist until there is a session to render, so fetching sooner feeds nothing.
  const watches = useWorkspaceWatches(sessionId === null ? null : workspaceId);
  // `.query`: this component only needs the ordinary loading/error/data state
  // for its three-state gate below — `hasEarlier`/`loadEarlier` are read off
  // `thread` (from `useGroveThread` in the parent), the same split every other
  // duplicate read on this pane already follows.
  const turns = useSessionTurns(workspaceId, sessionId).query;
  const activity = useActivityStream();
  const workspaceActivity = findWorkspaceActivity(activity.snapshot, workspaceId);
  const exitReason = native ? agentExited(workspaceActivity) : null;
  // Whether the fleet's ROOT is still working, read off the snapshot the page
  // already holds. `null` while the root is not in it, so a child's own claim
  // stands rather than every run reading stopped before the first frame lands.
  const rootState = workspaceActivity?.sessions.find((entry) => entry.session.session_id === sessionId)
    ?.activity.state;
  const parentWorking = rootState === undefined ? null : rootState === "working" || rootState === "starting";

  // ONE subscription for the one mounted, visible root — never a second stream
  // per card. Its cache is independent of `groveKeys.turns`, so a child update
  // never invalidates or refetches this pane's own transcript.
  const fleet = useSubagentFleet(sessionId === null ? null : workspaceId, sessionId);
  const fleetStale = useSubagentFleetStream(workspaceId, sessionId, sessionId !== null);
  const [openChild, setOpenChild] = useState<{ sessionId: string; label: string } | null>(null);
  const openSubagentTranscript = useCallback(
    (childSessionId: string, label: string) => setOpenChild({ sessionId: childSessionId, label }),
    [],
  );

  // No resolvable session means there is no transcript to render at all — the
  // only useful thing this pane can do is offer the remap that fixes it. But
  // `sessionId` is ITSELF derived from the activity snapshot, which is a query
  // too: reading `null` before that snapshot has ever arrived is "no session
  // yet", not "no session", and the picker's own empty copy ("No agent session
  // is attributed") is exactly the wrong-but-final claim this gate exists to
  // prevent — same defect as the welcome screen below, one layer up.
  if (sessionId === null) {
    if (activity.isPending) return <TranscriptSkeleton />;
    return (
      <SessionPicker workspaceId={workspaceId} resolvedSessionId={sessionId} />
    );
  }

  if (turns.isPending) return <TranscriptSkeleton />;
  if (turns.isError) {
    return (
      <ErrorState
        className="m-4"
        title="Couldn’t load this transcript"
        detail={turns.error.message}
        retrying={turns.isFetching}
        onRetry={() => void turns.refetch()}
      />
    );
  }

  return (
    <AssistantRuntimeProvider runtime={thread.runtime}>
      <GroveDataParts />
      {/* The coordinate a withheld tool body is fetched with. It belongs here
          rather than on the part: assistant-ui mounts `ToolCallPart` from a
          message part several providers down, with no route for a prop. */}
      <ToolBodyProvider source={{ kind: "workspace", workspaceId, sessionId }}>
        {/* The thumbs-down follow-up's reasons and submit, for the same reason
            the tool-body coordinate rides a provider: `TurnActions` mounts
            inside the thread with no route for a prop. */}
        <TurnFeedbackContext.Provider value={thread.feedback}>
        <DictationContext.Provider value={thread.dictation}>
        {/* While the agent works, its newest turn is still growing, so that
            turn's file summary waits for it to conclude. */}
        <LiveTurnContext.Provider
          value={thread.working ? (turns.data?.turns.at(-1)?.started_at ?? null) : null}
        >
        <div
          className="flex min-h-0 min-w-0 flex-1 flex-col"
          data-testid="transcript"
        >
          <ThreadPane
            workspaceId={workspaceId}
            thread={thread}
            narrow={narrow}
            queue={queue.data ?? null}
            watches={watches.data ?? null}
            fleet={fleet.data ?? null}
            fleetStale={fleetStale}
            fleetParentWorking={parentWorking}
            onOpenSubagentTranscript={openSubagentTranscript}
            exitReason={exitReason}
            native={native}
          />
        </div>
        </LiveTurnContext.Provider>
        </DictationContext.Provider>
        </TurnFeedbackContext.Provider>
        <SubagentTranscriptDialog
          workspaceId={workspaceId}
          sessionId={openChild?.sessionId ?? null}
          label={openChild?.label ?? null}
          onOpenChange={(open) => {
            if (!open) setOpenChild(null);
          }}
        />
      </ToolBodyProvider>
    </AssistantRuntimeProvider>
  );
}

/** An empty batch is the overwhelmingly common case, and a fresh `[]` on every
 * frame would defeat the memo below on its most valuable path. */
const NO_PENDING: GroveThreadState["pending"] = [];

/**
 * The thread, held STILL while the fleet moves under it.
 *
 * The page re-renders about once a second, because it reads the activity
 * snapshot and every `session_activity` frame replaces it — and `useGroveThread`
 * hands back a fresh object each time, so no `React.memo` on this component
 * could ever hit.
 *
 * Returning a MEMOISED ELEMENT is what fixes it: React skips a subtree whose
 * element is referentially unchanged, so the thread re-renders only when one of
 * the things it actually shows moves. Measured over a 30 s window of one frame
 * per second, on a six-turn transcript — scripting 3.65 s → 2.60 s, layouts
 * 60 → 0, style recalculations 247 → 89. Every one of those layouts was the
 * browser re-measuring a tree whose content had not changed.
 *
 * It stays live regardless: everything inside subscribes to the assistant-ui
 * runtime itself, which is the whole point of an external store, and the
 * parent's render was never what delivered a new message.
 */
function ThreadPane({
  workspaceId,
  thread,
  narrow,
  queue,
  watches,
  fleet,
  fleetStale,
  fleetParentWorking,
  onOpenSubagentTranscript,
  exitReason,
  native,
}: {
  workspaceId: string;
  thread: GroveThreadState;
  narrow: boolean;
  /** The workspace's steer queue, or null while it has not loaded yet. */
  queue: WorkspaceQueueView | null;
  /** Every watch whose callback lands here, or null while it has not loaded yet. */
  watches: WatchList | null;
  /** The root session's live child roster, or null while it has not loaded yet. */
  fleet: SubagentFleetData | null;
  /** The fleet's own stream disconnected; the card still shows its last snapshot. */
  fleetStale: boolean;
  /** Whether the fleet's root session is working; `null` while unknown. */
  fleetParentWorking: boolean | null;
  onOpenSubagentTranscript: (sessionId: string, label: string) => void;
  /** The primary native owner ended; sending revives it. */
  exitReason: string | null;
  /** A native session has an owned stream, so its loader can follow the live step. */
  native: boolean;
}) {
  const {
    todo,
    answering,
    answer,
    notice,
    isEmpty,
    hasEarlier,
    loadEarlier,
    loadingEarlier,
    sending,
    working,
    operation,
  } = thread;
  const pending = thread.pending.length === 0 ? NO_PENDING : thread.pending;
  // One mode picks both halves of the transcript's geometry — see
  // `thread-width.ts`, where the measure and the margin are one decision.
  const mode = narrow ? "split" : "full";
  const maxWidth = THREAD_WIDTH[mode];
  const inset = THREAD_INSET[mode];

  return useMemo(
    () => (
      <Thread
        components={
          isEmpty ? GROVE_THREAD_COMPONENTS : SUPPRESSED_WELCOME_COMPONENTS
        }
        maxWidth={maxWidth}
        inset={inset}
        hasEarlier={hasEarlier}
        loadingEarlier={loadingEarlier}
        onLoadEarlier={loadEarlier}
        composer={<WorkspaceComposerSurface workspaceId={workspaceId} exitReason={exitReason} />}
        footer={
          <>
            {/* FIRST in the footer, because it is the newest thing that
                happened and it sits where the next message would appear.
                It clears the instant the transcript or the queue shows the
                same text for real, so it never doubles either of them. */}
            {sending && <SendingEcho text={sending} />}
            {/* THE STATUS SHELF: watches and subagents rest as two small bubbles
                on one row, so the transcript keeps the height two closed cards
                used to take. Each opens into its card above the row. */}
            {/* The working loader shares the shelf's row with the bubbles instead of
                stacking a line of its own above them. It needs no condition beyond
                the agent working: a pending question means `waiting`. */}
            <StatusShelf
              leading={
                working ? (
                  <WorkingLoader operation={operation} liveWorkspaceId={native ? workspaceId : null} />
                ) : null
              }
              todo={todo}
              queue={queue}
              watches={watches}
              fleet={fleet}
              workspaceId={workspaceId}
              fleetStale={fleetStale}
              fleetParentWorking={fleetParentWorking}
              onOpenSubagentTranscript={onOpenSubagentTranscript}
            />
            {pending.map((group) => (
              <PendingQuestion
                key={group.groupId}
                group={group}
                submitting={answering}
                onSubmit={answer}
              />
            ))}
            {notice && (
              <p role="status" className="text-xs" data-testid="chat-notice">
                {notice}
              </p>
            )}
          </>
        }
      />
    ),
    [
      workspaceId,
      exitReason,
      native,
      maxWidth,
      inset,
      narrow,
      todo,
      queue,
      watches,
      fleet,
      fleetStale,
      fleetParentWorking,
      onOpenSubagentTranscript,
      pending,
      answering,
      answer,
      notice,
      isEmpty,
      hasEarlier,
      loadEarlier,
      loadingEarlier,
      sending,
      working,
      operation,
    ],
  );
}

/**
 * The prompt you just sent, until it shows up for real.
 *
 * Deliberately the plainest thing in the footer — one muted line, no card, no
 * spinner. It is not an event worth a surface of its own; it exists only so the
 * couple of seconds between pressing send and the daemon reporting the turn are
 * not silent. Anything heavier would then have to animate OUT, and a card that
 * appears and vanishes under every message is worse than the wait it covers.
 *
 * `role="status"` rather than `aria-live="assertive"`: it is a courtesy
 * confirmation, not something that should interrupt what a screen reader is
 * already saying.
 */
function SendingEcho({ text }: { text: string }) {
  return (
    <p
      role="status"
      data-testid="sending-echo"
      className="text-xs text-content-tertiary italic"
    >
      Sending: {text}
    </p>
  );
}

/** Everything that rides above the composer, on ONE row: the working loader, then the plan, queue, watches and subagents as bubbles. Opening one closes the others. A new status surface joins this row rather than stacking above it. */
function StatusShelf({
  leading,
  todo,
  queue,
  watches,
  fleet,
  workspaceId,
  fleetStale,
  fleetParentWorking,
  onOpenSubagentTranscript,
}: {
  /** What the agent is doing right now, at the row's start; the bubbles follow it. */
  leading: React.ReactNode;
  todo: React.ComponentProps<typeof TodoPanel>["todo"] | null | undefined;
  queue: WorkspaceQueueView | null;
  watches: WatchList | null;
  fleet: SubagentFleetData | null;
  workspaceId: string;
  fleetStale: boolean;
  fleetParentWorking: boolean | null;
  onOpenSubagentTranscript: (sessionId: string, label: string) => void;
}): React.ReactNode {
  const [open, setOpen] = useState<"plan" | "queue" | "watches" | "subagents" | null>(null);
  return (
    <div className={SHELF} data-testid="status-shelf">
      {leading ? <div className="min-w-0 flex-1">{leading}</div> : null}
      {todo && <TodoPanel todo={todo} open={open === "plan"} onOpenChange={(next) => setOpen(next ? "plan" : null)} />}
      {queue && <QueuePanel queue={queue} open={open === "queue"} onOpenChange={(next) => setOpen(next ? "queue" : null)} />}
      {watches && (
        <WatchesPanel
          watches={watches}
          open={open === "watches"}
          onOpenChange={(next) => setOpen(next ? "watches" : null)}
        />
      )}
      {fleet && (
        <SubagentFleetPanel
          fleet={fleet}
          workspaceId={workspaceId}
          stale={fleetStale}
          parentWorking={fleetParentWorking}
          onOpenTranscript={onOpenSubagentTranscript}
          open={open === "subagents"}
          onOpenChange={(next) => setOpen(next ? "subagents" : null)}
        />
      )}
    </div>
  );
}
