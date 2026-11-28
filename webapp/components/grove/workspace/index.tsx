"use client";

import { Activity, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  GlobeIcon,
  PanelRightIcon,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useDefaultLayout, usePanelRef, type LayoutStorage } from "react-resizable-panels";

import { ErrorState } from "@/components/elements/error-state";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { useCloseAnnotationOnUnmount } from "@/components/grove/annotation";
import { ShellHeader } from "@/components/grove/shell/shell-header";
import { shellTransition } from "@/components/grove/shell/shell-motion";
import { useSidebarUi } from "@/components/grove/shell/sidebar-state";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SplitHandle } from "@/components/grove/split-handle";
import { ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable";
import { cn } from "@/lib/utils";
import {
  findWorkspaceActivity,
  primarySessionId,
  primarySessionIdOf,
} from "@/lib/grove/adapters";
import { diagramOf, isWorkspaceGone } from "@/lib/grove/api";
import { workspaceLaunchHref } from "@/components/grove/fleet/project-context";
import {
  useActivityStream,
  useRemapSession,
  useSessionTurns,
  useWorkspaceCommits,
  useWorkspaceActivity,
  useWorkspacePeek,
  useWorkspaceSessions,
  useWorkspaceNode,
  useWorkspaceRepo,
} from "@/lib/grove/hooks";
import { useGroveThread } from "@/lib/grove/runtime";

import { ProvisionProgress } from "./provision-progress";
import { Transcript } from "./transcript";
import { TranscriptSkeleton } from "./transcript-skeleton";
import { WorkPanel } from "./work-panel";
import {
  canInterruptNative,
  panesShown,
  storedView,
  visiblePane,
  resolvedWorkspaceSelection,
  type PanelTab,
  type PaneView,
  type WorkspaceSelection,
} from "./selectors";
import { useMinWidth } from "./use-min-width";
import { useWorkspaceOnboardingDemands } from "@/components/grove/onboarding";

const SPLIT_MIN_WIDTH = 1024;

/** The tour's asks this page owns. */
const TOUR_KINDS = ["pane", "work-tab"] as const;

/** The split's persisted layout key, and the panel ids that layout is keyed by
 * — the ids must match the panels mounted at that moment or the restore lands
 * on the wrong panes. */
// `-40`: the default moved to 60/40, and a ratio saved under the old key would hide that.
const SPLIT_STORAGE_ID = "grove-workspace-split-40";
const SPLIT_PANELS = ["transcript", "work"];

/**
 * `useDefaultLayout` reads its storage DURING RENDER, and the server has no
 * `localStorage` — the default storage crashes the whole route there. The
 * server therefore restores nothing, which costs no layout shift: the split
 * only mounts behind a `matchMedia` check that is false until an effect runs,
 * so it never renders on the server or on the first client paint.
 */
const SPLIT_STORAGE: LayoutStorage = {
  getItem: (key) =>
    typeof window === "undefined" ? null : window.localStorage.getItem(key),
  setItem: (key, value) => {
    if (typeof window !== "undefined") window.localStorage.setItem(key, value);
  },
};

/**
 * Which pane a workspace was last left on, keyed PER WORKSPACE ID — a bare
 * "last pane" key would apply one workspace's choice to a different one, which
 * is worse than always resetting to the default.
 *
 * The work TAB is deliberately absent from this. It used to be persisted
 * alongside the pane, which meant arriving at a workspace put you back on
 * whatever its terminal was doing days ago; every visit now lands on Info (see
 * `resolvedWorkspaceSelection`), and a tab clicked during a visit lives in
 * component state for that visit only.
 */
const viewStorageKey = (id: string) => `grove-workspace-view:${id}`;

/** Defensive `localStorage` read: missing key, no `window` (SSR/edge), and a
 * disabled or throwing store (private browsing in some browsers) all read as
 * `null`, which remains "no reader choice" and lets the live default decide. */
function readPaneStorage(key: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** Best-effort write: a full or disabled store must not break switching
 * panes, so a thrown `setItem` is swallowed rather than surfaced. */
function writePaneStorage(key: string, value: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // best-effort persistence only
  }
}

/**
 * The workspace surface: the conversation on the left, the work on the right.
 *
 * ONE row of chrome above the content, and it opens the transcript's panel.
 * Wide, the transcript and the work panel are two shell panels with the
 * shell's gap between them; narrow, one pane shows inside the page panel.
 *
 * How the page gets its BOUNDED height — without a magic header constant — is
 * explained on `Surface` below, which is what enforces it.
 *
 * Owns its `ShellHeader` rather than letting the route render it, because the
 * breadcrumb wants the workspace TITLE and only the peek carries one — the
 * route has nothing but an id.
 */
export function Workspace({ id }: { id: string }) {
  const router = useRouter();
  const peek = useWorkspacePeek(id);
  const repo = useWorkspaceRepo(peek.data?.state);
  const node = useWorkspaceNode(id);
  const commits = useWorkspaceCommits(id);
  const { snapshot } = useActivityStream();
  // The per-workspace read is the SOURCE for this page and the snapshot is the
  // fallback, not the other way round: the snapshot describes every workspace
  // on the host, so gating first paint on it made a page about one workspace
  // wait for all of them (measured: 22.4 s of a 40.6 s bootstrap spent on two
  // OFFLINE workspaces this page never renders). Once the stream connects its
  // `session_activity` frames keep the row current exactly as before, which is
  // why the snapshot stays preferred where it is already in hand.
  const workspaceRow = useWorkspaceActivity(id);
  const activity = findWorkspaceActivity(snapshot, id) ?? workspaceRow.data ?? null;
  const sessionId = primarySessionId(snapshot, id) ?? primarySessionIdOf(workspaceRow.data);

  const sessions = useWorkspaceSessions(id);
  // A staged file belongs to this id's composer; an annotation pane open over
  // it has nowhere to save once the route leaves the id or unmounts.
  useCloseAnnotationOnUnmount(id);
  const { mutate: remapMutate } = useRemapSession(id);
  const switchSession = useCallback(
    (next: string) => remapMutate(next),
    [remapMutate],
  );
  const thread = useGroveThread({
    workspaceId: id,
    sessionId,
    snapshot,
    sessions: sessions.data,
    onSwitchSession: switchSession,
  });

  // This is intentionally a second observer of the same query `useGroveThread`
  // reads. React Query deduplicates it, and the raw turn count is the only
  // reliable boundary between an unborn transcript and a real (possibly later
  // growing) one.
  const turns = useSessionTurns(id, sessionId).query;
  const hasTranscript = (turns.data?.turns.length ?? 0) > 0;
  const wideEnoughToSplit = useMinWidth(SPLIT_MIN_WIDTH);
  const [selection, setSelection] = useState<WorkspaceSelection>({
    view: null,
    workTab: null,
  });
  const selectionWorkspaceId = useRef(id);

  // Navigating between workspace routes can retain this component instance. A
  // selection belongs to one workspace, never to the route slot, so clear it
  // synchronously before the new workspace first paints. The ref is a route
  // guard rather than UI state: it lets the restore effect reject a stale route
  // without adding a second render-state field.
  if (selectionWorkspaceId.current !== id) {
    selectionWorkspaceId.current = id;
    setSelection({ view: null, workTab: null });
  }

  // `null` is a deliberate state, not an encoded default: only it follows the
  // transcript rule. A stored or freshly clicked value remains authoritative
  // when the first turn arrives asynchronously.
  const { view, workTab } = resolvedWorkspaceSelection(hasTranscript, selection);
  // Never render `view` directly: below the breakpoint `split` is not on offer,
  // and holding it would leave no tab selected. See `visiblePane`.
  const paneView = visiblePane(view, wideEnoughToSplit);
  const showSplit = paneView === "split";

  // Latches true the first render a pane is shown, never back false: each
  // pane mounts once, lazily, on whichever visit — explicit or a width
  // fallback via `visiblePane` — first shows it, then stays mounted so a
  // later switch back finds it already there. Updated during render rather
  // than in an effect: an effect fires after paint, so the first frame a
  // pane becomes visible would still show it unmounted for one tick, which
  // is exactly the discontinuity this exists to remove. This is the
  // official React pattern for deriving state from the current render
  // (docs: "adjusting state when a prop changes") — it re-renders
  // synchronously before commit, and converges in one extra pass because
  // the second check always finds the flag already set.
  const shown = panesShown(paneView);
  const [transcriptMounted, setTranscriptMounted] = useState(() =>
    shown.includes("transcript"),
  );
  const [workMounted, setWorkMounted] = useState(() => shown.includes("work"));
  if (!transcriptMounted && shown.includes("transcript"))
    setTranscriptMounted(true);
  if (!workMounted && shown.includes("work")) setWorkMounted(true);

  // `WorkPanel` moves under a `ResizablePanelGroup` across
  // `SPLIT_MIN_WIDTH`, which unmounts it. Keeping its explicit selection here
  // preserves a tab chosen before that structural move.

  // Server and first client render must agree, so storage is restored only
  // after mount. Valid stored values are choices; absent and invalid ones stay
  // null and therefore continue to follow `resolvedWorkspaceSelection`. The
  // captured id rejects a stale effect from a route we have already left; the
  // functional update also makes a click that happens before this effect
  // authoritative.
  useEffect(() => {
    const stored = storedView(readPaneStorage(viewStorageKey(id)));
    setSelection((current) => {
      if (selectionWorkspaceId.current !== id) return current;
      return { ...current, view: current.view ?? stored };
    });
  }, [id]);

  // Visit-scoped, never written to storage: see `viewStorageKey`.
  const selectWorkTab = useCallback((tab: PanelTab) => {
    setSelection((current) => ({ ...current, workTab: tab }));
  }, []);

  // A diagram opening is the ONE event that takes the work tab without being
  // clicked, and it does so exactly once per collaboration identity.
  //
  // `undefined` is "not observed yet" and is deliberately distinct from `null`:
  // the FIRST value this page sees is recorded and never acted on, because on a
  // fresh load a descriptor that was already there says nothing about now. Only
  // a change observed live (none → open, or a reopen minting a new id) is the
  // agent actually opening a diagram, and a reader who moves to Terminal
  // afterwards is never dragged back.
  //
  // THE FIRST VALUE IS THE ONE THE PEEK ANSWERED WITH, never the gap before it.
  // `peek` is a query, so an unresolved read looks exactly like "no diagram" —
  // which turned every fresh load of a workspace that already had one into an
  // apparent `null` → id open, and landed the reader on Diagram. The whole
  // guard was defeated by a loading state. Measured on the built app: a
  // workspace with an open diagram selected Diagram on every reload.
  const diagramSessionId = peek.data
    ? (diagramOf(peek.data.state)?.session_id ?? null)
    : undefined;
  const announcedDiagram = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    if (diagramSessionId === undefined) return;
    const seen = announcedDiagram.current;
    announcedDiagram.current = diagramSessionId;
    if (seen === undefined || seen === diagramSessionId || diagramSessionId === null) return;
    selectWorkTab("diagram");
  }, [diagramSessionId, selectWorkTab]);

  // WIDE, THE SPLIT STAYS MOUNTED and the work panel collapses to nothing, so
  // toggling it never remounts either pane. The slide is the toggle's
  // `shellTransition`; the panels themselves change size in one step.
  const workPanelRef = usePanelRef();
  const workOpenSize = useRef(0);
  // The panel's size FOLLOWS the toggle, checked after every render and again
  // when the group first measures (`onResize` below): the group mounts late,
  // behind a width check, and restores a saved open layout whatever the toggle
  // says. Left open while hidden, it showed with no divider and inert content.
  const syncWorkPanel = () => {
    const panel = workPanelRef.current;
    if (!panel || panel.isCollapsed() === !showSplit) return;
    if (showSplit) panel.expand();
    else panel.collapse();
  };
  useLayoutEffect(syncWorkPanel);

  const changeView = (next: PaneView) => {
    setSelection((current) => ({ ...current, view: next }));
    writePaneStorage(viewStorageKey(id), next);
  };

  // The onboarding tour selects a pane and a work tab the way a click would.
  // A `split` ask on a narrow window falls through `visiblePane` like any
  // stored split does; the tab it names is still selected underneath.
  useWorkspaceOnboardingDemands(
    TOUR_KINDS,
    useCallback(
      (demand) => {
        if (demand.kind === "pane") {
          setSelection((current) => ({ ...current, view: demand.view }));
          return;
        }
        selectWorkTab(demand.tab);
        setSelection((current) => ({ ...current, view: current.view ?? "split" }));
      },
      [selectWorkTab],
    ),
  );

  // The library's own persistence, not a hand-rolled localStorage read: it
  // already knows to restore before first paint and to ignore layout changes
  // that were not the user's doing.
  const splitLayout = useDefaultLayout({
    id: SPLIT_STORAGE_ID,
    panelIds: SPLIT_PANELS,
    storage: SPLIT_STORAGE,
    onlySaveAfterUserInteractions: true,
  });

  // FALLS BACK TO THE NOUN, NEVER THE ID — the same rule `page.tsx`'s
  // `generateMetadata` already states for the tab title, which this header had
  // quietly not been following. An id is unreadable, is an identifier in the
  // least private surface the app has, and names a row rather than a thing.
  // It also became visible more often once `loading.tsx` landed: that file
  // paints "Workspace", so falling back to the id here made the header flash
  // Workspace → 59d472a0b0ef… → the real title on every single navigation.
  const title = peek.data?.state.title ?? "Workspace";

  // Where to land once this workspace is gone: a new one in the same project.
  // Captured while the snapshot still files it, because a kill removes the row
  // the answer is read from — by the time the 404 arrives it would say "/".
  const launchHref = useRef("/");
  const ownLaunchHref = workspaceLaunchHref(snapshot?.projects ?? [], id);
  if (ownLaunchHref !== null) launchHref.current = ownLaunchHref;
  const leave = useCallback(() => router.replace(launchHref.current), [router]);
  // A kill from anywhere — this page, the rail, the CLI, another tab — reads
  // back as a 404, and "Couldn't load" is the wrong answer to a workspace that
  // no longer exists. `replace`, so Back does not return to it either.
  const gone = peek.isError && isWorkspaceGone(peek.error);
  useEffect(() => {
    if (gone) leave();
  }, [gone, leave]);

  if (gone) {
    return (
      <Surface>
        <ShellHeader title={title} />
        <TranscriptSkeleton />
      </Surface>
    );
  }
  if (peek.isError) {
    return (
      <Surface>
        <ShellHeader title={title} />
        <ErrorState
          title="Couldn't load this workspace"
          detail={peek.error.message}
          retrying={peek.isFetching}
          onRetry={() => void peek.refetch()}
        />
      </Surface>
    );
  }
  if (!peek.data) {
    return (
      <Surface>
        <ShellHeader title={title} />
        <TranscriptSkeleton />
      </Surface>
    );
  }

  // A container build takes the whole surface: until it finishes there is no
  // tmux session to attach to and no transcript to read, and without saying so
  // the workspace reads offline for the entire build window.
  if (peek.data.state.status === "provisioning") {
    return (
      <Surface>
        <ShellHeader title={title} />
        <ProvisionProgress id={id} />
      </Surface>
    );
  }

  const transcript = (
    <Transcript
      workspaceId={id}
      sessionId={sessionId}
      thread={thread}
      narrow={showSplit}
      native={peek.data.state.native}
    />
  );
  const workPanel = (
    <WorkPanel
      peek={peek.data}
      activity={activity}
      commits={commits.data}
      repo={repo}
      node={node}
      privileged={{
        peek: peek.data,
        onKilled: leave,
        canInterrupt: peek.data.state.native ? canInterruptNative(peek.data.state) : thread.working,
        onExpandDiagram: () =>
          shellTransition(() => {
            selectWorkTab("diagram");
            changeView("work");
            useSidebarUi.getState().setCollapsed(true);
            useSidebarUi.getState().setMobileOpen(false);
          }),
      }}
      tab={workTab}
      onTabChange={selectWorkTab}
    />
  );

  // The header opens the TRANSCRIPT's panel: beside the work panel its band and
  // the work tabs close on one line, and alone it spans the page.
  const header = (
    <ShellHeader
      title={title}
      actions={
        <HeaderActions
          isPublic={peek.data.state.share_token !== null}
          toggleDocked={!showSplit}
        />
      }
    />
  );

  return (
    <Surface>
      <PaneToggle view={paneView} onChange={changeView} splitOffered={wideEnoughToSplit} />
      <div
        className="flex min-h-0 min-w-0 flex-1 flex-col"
        data-testid="workspace-page"
      >
        {wideEnoughToSplit ? (
          // Two shell panels with the shell's gap between them. Each pane is
          // its own scroll owner, so a long transcript never drags the
          // terminal with it. `autoSaveId` persists the ratio; the vendored
          // handle brings keyboard resizing with it, which a pointer-drag div
          // would not. The pane's own div carries the layout and the surface:
          // `Panel` owns its element's display and overflow and drops the
          // className. `h-full` is load-bearing — the panel wraps its child in
          // its OWN `overflow:auto` box, so a height-less child grows to its
          // full content and that box becomes the scroll owner.
          <ResizablePanelGroup
            id={SPLIT_STORAGE_ID}
            orientation="horizontal"
            defaultLayout={splitLayout.defaultLayout}
            onLayoutChanged={splitLayout.onLayoutChanged}
            className="min-h-0 flex-1"
          >
            <ResizablePanel id={SPLIT_PANELS[0]} defaultSize="60" minSize="30">
              <div className="shell-panel flex h-full min-h-0 min-w-0 flex-col" data-shell-pane="main">
                {header}
                {/* Named for the slide: the transcript centres its column, so
                    its picture is anchored on its centre (see `globals.css`). */}
                <div className="flex min-h-0 min-w-0 flex-1 flex-col" data-shell-pane="body">
                  {transcript}
                </div>
              </div>
            </ResizablePanel>
            <SplitHandle disabled={!showSplit} />
            <ResizablePanel
              id={SPLIT_PANELS[1]}
              defaultSize="40"
              minSize="25"
              collapsible
              collapsedSize={0}
              panelRef={workPanelRef}
              // Dragged shut, the panel is hidden: the toggle follows. Only an
              // open → closed move counts, never the first measure.
              onResize={(size) => {
                const wasOpen = workOpenSize.current > 0;
                workOpenSize.current = size.asPercentage;
                if (wasOpen && size.asPercentage === 0 && showSplit) changeView("transcript");
                else if (size.asPercentage > 0 && !showSplit) queueMicrotask(syncWorkPanel);
              }}
            >
              <div className="shell-panel pane-toggle-room flex h-full min-h-0 min-w-0 flex-col" data-shell-pane="side" inert={!showSplit}>
                {workMounted && workPanel}
              </div>
            </ResizablePanel>
          </ResizablePanelGroup>
        ) : (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            {header}
            {/* Both panes stay mounted once visited: `<Activity mode="hidden">`
                keeps a pane's component state and DOM intact while switching
                away from it, instead of tearing it down and rebuilding it from
                scratch — on a real transcript that rebuild is tens of
                thousands of nodes, which is the "choppy" delay this removes.
                The trade is deliberate: a hidden pane's nodes stay in the
                layout tree (React hides them with `display: none`, verified
                below), which is only affordable because the transcript is
                being windowed to its tail in parallel (#81) rather than kept
                whole forever.

                `display: none` already does the accessibility work: it drops
                the subtree from both the a11y tree and the tab order with no
                `aria-hidden`/`inert` needed, so none is added here — verified
                against a live React 19.2 build (Playwright: the hidden pane's
                content is absent from the accessibility snapshot, and `Tab`
                from the pane switcher lands on the document body, not on it).

                Crossing into/out of `split` still remounts both panes — see
                the branch above and the `showSplit` comment on `SPLIT_PANELS`
                for why that one is left alone. */}
            {transcriptMounted && (
              <Activity mode={paneView === "transcript" ? "visible" : "hidden"}>
                {transcript}
              </Activity>
            )}
            {workMounted && (
              <Activity mode={paneView === "work" ? "visible" : "hidden"}>
                {workPanel}
              </Activity>
            )}
          </div>
        )}
      </div>
    </Surface>
  );
}

/**
 * The workspace fills its shell slot exactly, never more.
 *
 * Deliberately NOT `absolute inset-0`. The shell's only `relative` ancestor is
 * the row that also contains the rail, so absolute positioning resolves against
 * the WHOLE viewport and the workspace paints over the sidebar — the header's
 * title landing on top of the brand. A plain flex child stays inside the
 * content column, and the bounded height it needs is already there: the shell
 * row is `h-dvh` and the slot is `h-full flex-1 overflow-hidden`, so `min-h-0`
 * here is what lets each pane below own its own scroll.
 */
function Surface({ children }: { children: React.ReactNode }) {
  // `relative` anchors the pane toggle; pages still never position themselves.
  return <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">{children}</div>;
}

/**
 * What the header reports beside the title, and room for the pane toggle.
 *
 * It no longer acts or narrates. Send keys is a card on Controls, and the
 * agent's status note renders on the Task card, where it can be read without
 * a scrolling sentence moving inside a band whose job is to stay still.
 */
function HeaderActions({
  isPublic,
  toggleDocked,
}: {
  isPublic: boolean;
  /** The pane toggle sits over this band, so the band keeps its slot. */
  toggleDocked: boolean;
}) {
  return (
    <div className="workspace-pane-actions flex min-w-0 items-center gap-2 self-stretch">
      {isPublic && (
        <Badge variant="secondary" className="shrink-0">
          <GlobeIcon aria-hidden />
          Public
        </Badge>
      )}
      {toggleDocked ? <span aria-hidden className={PANE_TOGGLE_BOX} /> : null}
    </div>
  );
}

/** One target and offset for the fixed toggle and the header's slot. */
const PANE_TOGGLE_BOX = "header-toggle pane-toggle-box shrink-0";

/**
 * WHICH PANE IS SHOWING. Nothing else.
 *
 * ONE toggle at ONE fixed point, the rail toggle's twin: the surface's top
 * right corner. It belongs to the header's band while the work panel is away
 * and to the work panel's band once that has slid in, without moving.
 */
function PaneToggle({
  view,
  onChange,
  splitOffered,
}: {
  view: PaneView;
  onChange: (view: PaneView) => void;
  splitOffered: boolean;
}) {
  // Two states, one control: the transcript alone, or the transcript's
  // companion — beside it where the window has room, instead of it where not.
  const other: PaneView = splitOffered ? "split" : "work";
  const on = view !== "transcript";

  return (
    <div
      className="workspace-header shell-pane-toggle pointer-events-none absolute z-10 flex items-center border-b border-transparent pr-4"
      // Split, the band it sits over is inside a panel's edge.
      data-split={splitOffered}
    >
      <TooltipIconButton
        variant="ghost"
        size="icon"
        tooltip={on ? "Hide panel" : "Show panel"}
        side="bottom"
        aria-pressed={on}
        aria-label={`${on ? "Hide" : "Show"} ${PANE_CHROME[other].label.toLowerCase()} view`}
        onClick={() =>
          // Opening the panel hides the rail in the same commit, so both slide together.
          shellTransition(() => {
            if (!on) useSidebarUi.getState().setCollapsed(true);
            onChange(on ? "transcript" : other);
          })
        }
        // The left toggle's twin: same target, icon, tone and mirrored inset.
        className={cn(PANE_TOGGLE_BOX, "pointer-events-auto")}
        data-testid="pane-toggle"
      >
        <PanelRightIcon className="header-panel-icon size-4" />
      </TooltipIconButton>
    </div>
  );
}

const PANE_CHROME: Record<PaneView, { label: string }> = {
  transcript: { label: "Transcript" },
  work: { label: "Work" },
  split: { label: "Split" },
};
