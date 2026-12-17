"use client";

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
} from "react";

import { usePathname, useRouter } from "next/navigation";

import { Sheet, SheetClose, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { XIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  accountSummaries,
  EMPTY_COUNTS,
  EMPTY_PROGRESS,
  fleetAttention,
  fleetCounts,
  quotaSummary,
  fleetProgress,
  projectContext,
  systemFacts,
  workspaceContext,
} from "@/lib/grove/adapters";
import { useUsageQuotas } from "@/lib/grove/hooks/usage";
import { useInboxUnread, useMe, useWhoami } from "@/lib/grove/hooks";
import { AnnotationHost } from "@/components/grove/annotation";
import { AddProjectDialog } from "@/components/grove/projects";
import { LaunchDraftProvider } from "@/components/grove/launch/launch-draft";
import { FleetOverlays, useFleetStream } from "@/components/grove/fleet";
import {
  filterRows,
  fleetFacets,
  NO_FILTER,
  sortedFleetRows,
  type FleetFilter,
} from "@/components/grove/fleet/filter";
import { useProjectContext, scopeFleetRows } from "@/components/grove/fleet/project-context";
import { useUnreadTracking } from "@/components/grove/fleet/unread";
import type { FleetSearchController } from "@/components/grove/fleet/fleet-palette";
import { AppSidebar, RailToggle } from "@/components/grove/shell/app-sidebar";
import { RAIL_WIDTH } from "./rail-width";
import {
  useRouteCollapse,
  useSidebarShortcuts,
  hoverRail,
  useSidebarUi,
} from "./sidebar-state";

/** Shell-owned state makes the two rail mounts and the single palette agree. */
function useFleetSearch(
  snapshot: ReturnType<typeof useFleetStream>["snapshot"],
  project: ReturnType<typeof useProjectContext>,
): FleetSearchController {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<FleetFilter>({ ...NO_FILTER, groupBy: "project" });
  const allRows = useMemo(() => sortedFleetRows(snapshot), [snapshot]);
  const scopedRows = useMemo(
    () => scopeFleetRows(allRows, project.context),
    [allRows, project.context],
  );
  const me = useMe().data?.subject;
  const visibleRows = useMemo(
    () => filterRows(scopedRows, filter, me),
    [scopedRows, filter, me],
  );
  const facets = useMemo(() => fleetFacets(scopedRows), [scopedRows]);

  return useMemo(
    () => ({ open, filter, allRows, scopedRows, visibleRows, facets, setOpen, setFilter }),
    [allRows, facets, filter, open, scopedRows, visibleRows],
  );
}

/**
 * The status footer's four sections, from the queries the shell already holds.
 *
 * Reads the SAME fleet snapshot the rail renders rather than opening a second
 * subscription — the "one `EventSource` per APP" rule this shell already owns.
 * Quota and identity are ordinary cached queries; both are served from the
 * daemon's own TTL cache, so a permanently-mounted footer costs no upstream
 * request per render.
 *
 * Context is route-derived: on `/w/<id>` the open workspace answers, and
 * everywhere else the rail's selected project does. Mixing the two — one
 * project's name beside another workspace's branch — is the one thing this
 * band must never do, so exactly one of the two branches runs.
 */
function useFooterData(
  stream: ReturnType<typeof useFleetStream>,
  project: ReturnType<typeof useProjectContext>,
) {
  const pathname = usePathname();
  const quotas = useUsageQuotas();
  const whoami = useWhoami();

  const workspaceId = pathname.startsWith("/w/")
    ? (pathname.split("/")[2] ?? null)
    : null;
  const connected = stream.phase === "online" && !stream.error;

  const context = useMemo(() => {
    if (workspaceId !== null) {
      const open = workspaceContext(stream.snapshot, workspaceId);
      if (open !== null) return open;
    }
    return projectContext(stream.snapshot, project.selectedProjectCwd);
  }, [project.selectedProjectCwd, stream.snapshot, workspaceId]);

  // Counts are honest about the stream rather than the cache: a disconnected
  // stream holds whatever it last saw, and rendering that as a live count is
  // the silently-stale answer the footer's own contract refuses.
  const counts = useMemo(
    () => (connected ? fleetCounts(stream.snapshot) : EMPTY_COUNTS),
    [connected, stream.snapshot],
  );
  const accounts = useMemo(() => accountSummaries(quotas.data), [quotas.data]);
  const system = useMemo(() => systemFacts(whoami.data), [whoami.data]);
  // Gated on the stream for the same reason the counts are: a cached snapshot
  // read as a live aggregate is the silently-stale answer.
  const progress = useMemo(
    () => (connected ? fleetProgress(stream.snapshot) : EMPTY_PROGRESS),
    [connected, stream.snapshot],
  );
  const attention = useMemo(
    () => (connected ? fleetAttention(stream.snapshot) : 0),
    [connected, stream.snapshot],
  );

  const quota = useMemo(() => quotaSummary(accounts), [accounts]);
  const usageAttention = quota.state === "exhausted" || quota.state === "near" || quota.state === "stale" ? quota.count : 0;

  return { context, counts, accounts, system, connected, progress, attention, usageAttention };
}

/** The app's one shell, fleet stream, search controller, and app-level overlays. */
export function AppShell({ children }: { children: React.ReactNode }) {
  const collapsed = useSidebarUi((state) => state.collapsed);
  const peek = useSidebarUi((state) => state.collapsed && state.peek);
  // WHERE THE POINTER IS decides whether the peek stays, not enter/leave pairs:
  // a leave is never delivered when a preview card or menu unmounts under the
  // pointer, and the rail then stayed up with nothing hovering it. Inside means
  // left of the panel's edge, or in a menu the rail opened (never a tooltip).
  const railRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!peek) return;
    const onMove = (event: PointerEvent): void => {
      const edge = railRef.current?.firstElementChild?.getBoundingClientRect().right ?? 0;
      const target = event.target instanceof Element ? event.target : null;
      const inMenu =
        target?.closest("[data-radix-popper-content-wrapper], [role='dialog']") != null &&
        target.closest("[role='tooltip'], [data-slot='tooltip-content']") == null;
      hoverRail(event.clientX <= edge || inMenu);
    };
    const onExit = (): void => hoverRail(false);
    document.addEventListener("pointermove", onMove);
    document.documentElement.addEventListener("pointerleave", onExit);
    return () => {
      document.removeEventListener("pointermove", onMove);
      document.documentElement.removeEventListener("pointerleave", onExit);
    };
  }, [peek]);
  const mobileOpen = useSidebarUi((state) => state.mobileOpen);
  const setMobileOpen = useSidebarUi((state) => state.setMobileOpen);
  const stream = useFleetStream();
  const project = useProjectContext(stream.snapshot?.projects ?? []);
  const search = useFleetSearch(stream.snapshot, project);
  const footer = useFooterData(stream, project);
  const inboxUnread = useInboxUnread();
  const searchOpener = useRef<HTMLElement | null>(null);
  const [searchAfterSheet, setSearchAfterSheet] = useState(false);
  const pathname = usePathname();
  useSidebarShortcuts();
  useRouteCollapse(pathname);
  useUnreadTracking(
    stream.snapshot,
    pathname.startsWith("/w/") ? (pathname.split("/")[2] ?? null) : null,
  );

  const router = useRouter();
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key.toLowerCase() !== "k" || !(event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      // Shift turns the search chord into Fleet's; the rail prints both.
      if (event.shiftKey) {
        if (mobileOpen) setMobileOpen(false);
        router.push("/fleet");
        return;
      }
      if (!search.open) {
        searchOpener.current = document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
      }
      if (mobileOpen) {
        setSearchAfterSheet(true);
        setMobileOpen(false);
        return;
      }
      search.setOpen(!search.open);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen, router, search, setMobileOpen]);

  useEffect(() => {
    if (mobileOpen || !searchAfterSheet) return;
    setSearchAfterSheet(false);
    search.setOpen(true);
  }, [mobileOpen, search, searchAfterSheet]);

  const openSearch = (event: ReactMouseEvent<HTMLButtonElement>): void => {
    searchOpener.current = event.currentTarget;
    if (mobileOpen) {
      setSearchAfterSheet(true);
      setMobileOpen(false);
      return;
    }
    search.setOpen(true);
  };

  const closeSearch = (): void => {
    search.setOpen(false);
  };

  const returnFocus = (): void => {
    const opener = searchOpener.current;
    if (opener?.isConnected) {
      opener.focus();
      return;
    }
    document.querySelector<HTMLButtonElement>("[data-testid=\"shell-sidebar-sheet\"]")?.focus();
  };

  return (
    // One column: the rail+page ROW, then the status footer beneath both.
    // The row keeps `relative` and `h-dvh`'s bounded height moves to the
    // column, so the rail's absolutely-positioned descendants still resolve
    // against the row that CONTAINS the rail — the trap `webapp/CLAUDE.md`
    // records as a page painting over the brand.
    // The creation draft wraps the whole shell: the landing composer lives in
    // the page and More options in the overlays, and both edit ONE draft.
    <LaunchDraftProvider>
    <div className="shell-canvas flex h-dvh w-full flex-col overflow-hidden">
      <div className="relative flex min-h-0 w-full flex-1 overflow-hidden">
      {/* THREE STATES. Open: in the flow at RAIL_WIDTH, drawn on the canvas with
          no fill or rule of its own. Closed: a zero-width slot with the rail
          transparent in place. Peek: still zero-width, so the page does not
          move, with the rail fading in as a floating panel over it. */}
      <aside
        data-testid="app-sidebar"
        data-collapsed={collapsed}
        data-peek={peek}
        inert={collapsed && !peek}
        ref={railRef}
        className={cn(
          // No width tween: `shellTransition` slides a snapshot instead.
          "shell-rail-slot relative z-30 hidden h-full shrink-0 md:block",
          collapsed ? "w-0" : RAIL_WIDTH,
        )}
      >
        <div
          className={cn(
            RAIL_WIDTH,
            "flex h-full flex-col transition-[opacity,box-shadow,background-color,border-color] duration-150 ease-out motion-reduce:transition-none",
            collapsed && !peek && "pointer-events-none opacity-0",
            peek && "rail-peek",
          )}
        >
          <AppSidebar
            collapsed={false}
            stream={stream}
            project={project}
            search={search}
            onOpenSearch={openSearch}
            fleetAttention={footer.attention}
            inboxUnread={inboxUnread}
            usageAttention={footer.usageAttention}
          />
        </div>
      </aside>
      <RailToggle />

      <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
        <SheetContent
          side="left"
          showCloseButton={false}
          className="flex w-full flex-col p-0 sm:max-w-none"
        >
          <SheetTitle className="sr-only">Grove workspaces</SheetTitle>
          <div
            className="flex min-h-0 flex-1 flex-col"
            onClick={(event) => {
              if (
                event.target instanceof Element &&
                event.target.closest("a[href]")
              ) {
                setMobileOpen(false);
              }
            }}
          >
            <AppSidebar
              collapsed={false}
              stream={stream}
              project={project}
              search={search}
              onOpenSearch={openSearch}
              fleetAttention={footer.attention}
              inboxUnread={inboxUnread}
              usageAttention={footer.usageAttention}
              headerAction={
                <SheetClose asChild>
                  <TooltipIconButton
                    tooltip="Close"
                    aria-label="Close"
                    variant="outline"
                    className="bg-transparent dark:bg-transparent border-edge-control size-6 min-h-[24px] min-w-[24px] [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
                  >
                    <XIcon />
                  </TooltipIconButton>
                </SheetClose>
              }
            />
          </div>
        </SheetContent>
      </Sheet>

      {/* The stage holds the page panel, and an annotation panel beside it
          while one is open. `AnnotationHost` draws both, so they share one gap. */}
      <div className="shell-stage flex h-full min-w-0 flex-1 flex-col overflow-hidden">
        <AnnotationHost>{children}</AnnotationHost>
        <AddProjectDialog />
      </div>

      <FleetOverlays
        search={search}
        onSearchOpenChange={(open) => {
          if (open) search.setOpen(true);
          else closeSearch();
        }}
        onSearchCloseAutoFocus={returnFocus}
      />
      </div>


    </div>
    </LaunchDraftProvider>
  );
}
