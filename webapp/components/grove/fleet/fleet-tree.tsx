"use client";

import { memo, useCallback, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  CircleIcon, ChevronDownIcon, ExternalLinkIcon, FileTextIcon, GitForkIcon, MoreHorizontalIcon, PencilIcon, PinIcon, PinOffIcon, PlusIcon, Trash2Icon } from "lucide-react";

import { useSidebarPins, useSetSidebarPin } from "@/lib/grove/hooks/sidebar-pins";
import { splitPinned } from "./sidebar-pins";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { ConnectionState } from "@/components/elements/connection-state";
import { ErrorState } from "@/components/elements/error-state";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { LoopingText } from "@/components/grove/overflow-text";
import { WorkingMark } from "@/components/grove/working-loader";
import { KillDialog } from "@/components/grove/workspace/kill-dialog";
import { useAgents, useWorkspaceActions, useWorkspaceRepo } from "@/lib/grove/hooks";
import { forkTargets } from "./fork-targets";
import { lastTranscriptIso, replyCount } from "@/lib/grove/adapters";
import { useNow } from "@/components/grove/relative-time";
import { useHasUnread } from "./unread";
import { FleetFilterMenu } from "./fleet-filter";
import { NodeLabel, ProjectLabel } from "@/components/grove/entity";
import {
  ProjectContextPicker,
  projectContextLabel,
  projectLaunchHref,
  workspaceLaunchHref,
  scopeFleetRows,
  type ProjectContextController,
} from "./project-context";
import { UnreadDot } from "./workspace-metrics";
import { SessionOverview } from "./session-overview";
import { OVERVIEW_COLLISION_PADDING, overviewAlign, type OverviewAlign } from "./overview-placement";
import {
  RenameWorkspaceDialog,
  type WorkspaceEditField,
} from "./rename-workspace-dialog";
import {
  activeFilterCount,
  agentStateOf,
  filterRows,
  fleetGroups,
  type FleetFilter,
} from "./filter";
import { agentLabel, attentionLabel, railDotTone, railTone, type RailDotTone } from "./tokens";
import type { FleetSearchController } from "./fleet-palette";
import type { FleetRow } from "./types";
import type { FleetStream } from "./use-fleet";

/** The scoped rail list. Its search/filter controller belongs to the one AppShell that owns both rail mounts. */
export function FleetTree({
  collapsed,
  stream,
  project,
  search,
  nav,
}: {
  collapsed: boolean;
  stream: FleetStream;
  project: ProjectContextController;
  search: FleetSearchController;
  /** The shell's destinations, listed under New workspace as rows of the same column. */
  nav?: React.ReactNode;
}): React.ReactNode {
  const pathname = usePathname();
  const pins = useSidebarPins();
  const setPin = useSetSidebarPin();
  const onPinChange = useCallback((id: string, pinned: boolean) => {
    setPin.mutate({ id, pinned });
  }, [setPin.mutate]);
  const projects = stream.snapshot?.projects ?? [];
  const rows = search.scopedRows;
  const workers = search.visibleRows;
  // Grouped under its project heading even when one project is in scope, so
  // the rail reads the same in either context.
  const groupBy = search.filter.groupBy;
  // One clock for the whole list; each row only learns whether it has gone quiet.
  const now = useNow();
  // Pinned sessions are their own leading group, whatever project they belong to.
  const { pinned, rest } = useMemo(() => splitPinned(workers, pins.data ?? []), [workers, pins.data]);
  const groups = useMemo(() => fleetGroups(rest, groupBy), [rest, groupBy]);
  // shortcut: folded groups live in memory only, persist them if a fold must survive a reload.
  const [folded, setFolded] = useState<ReadonlySet<string>>(new Set());
  const toggleFolded = (key: string): void => {
    setFolded((current) => {
      const next = new Set(current);
      if (!next.delete(key)) next.add(key);
      return next;
    });
  };
  const currentRow = search.allRows.find((row) => onWorkspace(pathname, row.workspace.state.id));
  const outsideContext = currentRow && project.context.kind !== "all" &&
    !rows.some((row) => row.workspace.state.id === currentRow.workspace.state.id);
  const showCurrentProject = (): void => {
    const owner = projects.find((candidate) => candidate.workspaces.some(
      (workspace) => workspace.state.id === currentRow?.workspace.state.id,
    ));
    if (owner) project.selectProject(owner.cwd);
  };

  const loading = stream.isPending && stream.snapshot === undefined;
  const filtering = search.filter.query.trim() !== "" || activeFilterCount(search.filter) > 0;

  return (
    <div
      data-testid="fleet-tree"
      className={cn(
        "relative flex flex-1 flex-col gap-3 transition-[padding] duration-200",
        collapsed
          ? "w-full overflow-hidden px-2 pt-1 [@media(pointer:coarse)]:px-0.5"
          // Every rail line starts at this 1rem inset; rows bleed their own padding past it.
          // The 6px scrollbar (globals.css) is always reserved and counted in the right inset, so
          // a long list cannot make the right gutter wider than the left.
          // Never sideways: rows bleed 0.625rem past the text line, which at a small root is a
          // fraction wider than the 1rem-6px right inset, and `overflow-y: auto` alone made x scroll.
          // shortcut: Firefox's thin gutter is ~8px, so its right inset is ~2px wide; revisit if that shows.
          : "w-full overflow-x-hidden overflow-y-auto p-4 pr-[calc(1rem-6px)] [scrollbar-gutter:stable]",
      )}
    >
      <div hidden={collapsed}>
        <ProjectContextPicker
          projects={projects}
          context={project.context}
          onSelect={project.selectProject}
          status={stream.error ? "error" : loading ? "loading" : "ready"}
        />
      </div>
      <div className={cn("flex flex-col gap-0.5", !collapsed && "-mx-2.5")}>
        <div className="flex items-center gap-1.5">
          <NewWorkspaceButton collapsed={collapsed} href={projectLaunchHref(project.context)} />
          {collapsed ? null : (
            <>
              <Separator orientation="vertical" className="data-[orientation=vertical]:h-4" />
              <FleetFilterMenu
                variant="sidebar"
                filter={search.filter}
                onFilterChange={search.setFilter}
                facets={search.facets}
              />
            </>
          )}
        </div>
        {nav}
      </div>
      {/* The destinations end here; the sessions (pinned first) start below. */}
      {collapsed ? null : <Separator data-testid="rail-nav-divider" />}

      {/* Keep the list intrinsic-height so its overflow cannot bypass the scroller's bottom padding. */}
      <div
        aria-hidden={collapsed}
        inert={collapsed}
        className={cn(
          "flex shrink-0 flex-col gap-3 transition-opacity duration-150",
          collapsed && "pointer-events-none opacity-0",
        )}
      >
        <ConnectionState phase={stream.phase} className="max-w-none" />

        {stream.error ? (
          <ErrorState
            className="max-w-none"
            title="Cannot reach the daemon"
            detail={stream.error.message}
            retrying={false}
            onRetry={stream.refetch}
          />
        ) : null}

        {pins.error ? (
          <ErrorState
            className="max-w-none"
            title="Cannot load session pins"
            detail={pins.error.message}
            retrying={pins.isFetching}
            onRetry={() => { void pins.refetch(); }}
          />
        ) : null}

        {outsideContext && !loading ? (
          <div className="flex flex-wrap items-center gap-1 text-xs text-content-tertiary" data-testid="rail-outside-context">
            <span>Open workspace is outside this view.</span>
            <Button variant="ghost" size="sm" className="min-h-[28px] px-1" onClick={showCurrentProject}>
              Show its project
            </Button>
          </div>
        ) : null}

        {loading ? <FleetSkeleton /> : null}

        {!loading && workers.length === 0 ? (
          <div
            className="flex flex-col items-start gap-2 py-4"
            data-testid="fleet-empty-rail"
          >
            <p className="text-sm text-content-tertiary">
              {project.context.kind === "missing"
                ? "This project is no longer available."
                : filtering ? "No workspaces match." : "No workspaces yet."}
            </p>
            {project.context.kind === "missing" ? (
              <Button variant="outline" size="sm" onClick={() => project.selectProject(null)}>
                All projects
              </Button>
            ) : null}
            {filtering ? (
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                onClick={() => search.setFilter({ ...search.filter, query: "", attentionOnly: false, hiddenStates: [], hiddenProjects: [] })}
                data-testid="fleet-clear-filter-rail"
              >
                Clear the filter
              </Button>
            ) : null}
          </div>
        ) : null}

        {[
          ...(pinned.length > 0 ? [{ key: PINNED_GROUP, repoName: null, node: null, rows: pinned }] : []),
          ...groups,
        ].map((group) => {
          const isPinned = group.key === PINNED_GROUP;
          const open = !folded.has(group.key);
          return (
            <section
              key={group.key}
              aria-label={isPinned ? "Pinned workspaces" : group.repoName ? `${group.repoName} workspaces` : "Recent workspaces"}
              className="-mx-2.5 flex flex-col gap-0.5 [section+&]:mt-1"
              data-testid={isPinned ? "fleet-rail-pinned" : "fleet-rail-group"}
            >
              {isPinned ? (
                <RailGroupHeading open={open} onToggle={() => toggleFolded(group.key)}>
                  <span className="flex min-w-0 items-center gap-1">
                    <PinIcon aria-hidden className="size-[1em] shrink-0" />
                    Pinned
                  </span>
                </RailGroupHeading>
              ) : group.repoName ? (
                <RailGroupHeading
                  open={open}
                  onToggle={() => toggleFolded(group.key)}
                  launch={{ href: workspaceLaunchHref(projects, group.rows[0].workspace.state.id) ?? "/", label: `New workspace in ${group.repoName}` }}
                >
                  <ProjectLabel name={group.repoName} />
                  {group.node ? (
                    <NodeLabel name={group.node} host={"nodeIsHost" in group && group.nodeIsHost} className="shrink-0" />
                  ) : null}
                </RailGroupHeading>
              ) : null}
              {/* Folded rows stay mounted so the group can animate both ways. */}
              <div className="fold" data-open={open} inert={!open}>
              {/* Headed groups indent their rows from the rail's start line. The indent alone
                  carries the grouping: a hairline down that line read as clutter beside the row marks. */}
              <div className={cn("flex flex-col gap-0.5", (isPinned || group.repoName) && "ml-2.5 pl-1")}>
              {group.rows.map((row) => (
                <WorkspaceRow
                  key={row.workspace.state.id}
                  row={row}
                  active={onWorkspace(pathname, row.workspace.state.id)}
                  launchHref={workspaceLaunchHref(projects, row.workspace.state.id) ?? "/"}
                  pinned={isPinned}
                  dormant={now !== null && now - Date.parse(lastTranscriptIso(row.workspace) ?? row.workspace.state.created_at) > DORMANT_AFTER_MS}
                  pinDisabled={pins.data === undefined || setPin.isPending}
                  onPinChange={onPinChange}
                />
              ))}
              </div>
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}

/** The rail's primary destination is the landing composer, scoped when one project is selected. */
function NewWorkspaceButton({
  collapsed,
  href,
}: {
  collapsed: boolean;
  href: string;
}): React.ReactNode {
  const button = (
    <Button
      asChild
      variant="ghost"
      size="sm"
      // The shell's nav rows' geometry, so New workspace heads their column.
      className={cn(
        "min-h-[28px] min-w-[28px] justify-start overflow-hidden font-normal transition-all duration-200 [@media(pointer:coarse)]:min-h-[44px] [@media(pointer:coarse)]:min-w-[44px]",
        collapsed
          ? "h-8 w-8 gap-0 px-2 has-[>svg]:px-2"
          : "h-8 min-w-0 flex-1 gap-2 px-2.5 has-[>svg]:px-2.5",
      )}
    >
      <Link href={href} aria-label="New workspace" data-testid="fleet-create-rail">
        <PlusIcon className="size-4" />
        <span
          className={cn(
            "overflow-hidden whitespace-nowrap transition-all duration-200",
            collapsed ? "max-w-0 opacity-0" : "max-w-32 opacity-100",
          )}
        >
          New workspace
        </span>
      </Link>
    </Button>
  );

  return (
    <Tooltip>
      <TooltipTrigger asChild>{button}</TooltipTrigger>
      {collapsed ? <TooltipContent side="right">New workspace</TooltipContent> : null}
    </Tooltip>
  );
}

/**
 * The trailing column every rail line shares: a group's "+" sits over its
 * rows' marks and options buttons, so the right edge reads as one column.
 */
// right-0.5 puts the 16px glyph in a 28px target on the rail's 1rem right inset, mirroring the start line.
const TRAILING = "absolute inset-y-0 right-0.5 my-auto";
const TRAILING_TARGET = "min-h-[28px] min-w-[28px] text-content-tertiary hover:text-content-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11";

// Fills live on `.rail-row` in globals.css as one interaction ladder (rest →
// hover → selected), never keyed on what a row reports. The link stays
// transparent so it cannot paint over the row's fill.
const ROW_STATES = cn(
  "bg-transparent",
  "active:bg-accent dark:active:bg-accent",
  "focus-visible:ring-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
);

/** The workspace's own page, or a page under it such as one of its artifacts. */
function onWorkspace(pathname: string, id: string): boolean {
  return pathname === `/w/${id}` || pathname.startsWith(`/w/${id}/`);
}

/** A session with no transcript movement for this long recedes, once it is read and asks for nothing. */
const DORMANT_AFTER_MS = 60 * 60 * 1000;

/** A key no repository root can equal, so the pinned group folds on its own. */
const PINNED_GROUP = "\u0000pinned";

/** A group's title: the name folds the group, and a project's "+" starts a workspace in it. */
function RailGroupHeading({
  children,
  open,
  onToggle,
  launch,
}: {
  children: React.ReactNode;
  open: boolean;
  onToggle(): void;
  launch?: { href: string; label: string };
}): React.ReactNode {
  return (
    <div className="relative flex min-h-8 min-w-0 items-center pr-10 pl-2.5 [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:pr-14" data-testid="fleet-project-heading">
      <h2 className="flex min-w-0">
        <button
          type="button"
          aria-expanded={open}
          onClick={onToggle}
          className="flex min-w-0 items-center gap-1 text-sm font-medium text-content-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          data-testid="fleet-group-toggle"
        >
          {children}
          <ChevronDownIcon aria-hidden className={cn("size-3.5 shrink-0 transition-transform", !open && "-rotate-90")} />
        </button>
      </h2>
      {launch ? (
        <TooltipIconButton asChild tooltip={launch.label} className={cn(TRAILING, TRAILING_TARGET)}>
          <Link href={launch.href} data-testid="fleet-group-create">
            <PlusIcon />
          </Link>
        </TooltipIconButton>
      ) : null}
    </div>
  );
}

/** One workspace navigation row: the title, and one trailing mark for what it reports. */
const WorkspaceRow = memo(function WorkspaceRow({
  row,
  active,
  launchHref,
  pinned,
  dormant,
  pinDisabled,
  onPinChange,
}: {
  row: FleetRow;
  active: boolean;
  /** A new workspace in this row's project — where deleting the open one lands. */
  launchHref: string;
  pinned: boolean;
  /** No transcript movement for over an hour. */
  dormant: boolean;
  pinDisabled: boolean;
  onPinChange(id: string, pinned: boolean): void;
}): React.ReactNode {
  const { state, phase } = row.workspace;
  const router = useRouter();
  const [menuOpen, setMenuOpen] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [killing, setKilling] = useState(false);
  const [editField, setEditField] = useState<WorkspaceEditField>("title");
  // Read where the card sits on the same event Radix opens on, so the panel
  // grows toward the viewport's middle. `pointerenter` is not enough: a pointer
  // already resting on a card after a navigation or scroll never re-enters it,
  // and the panel then opened centred against a stale default. `setAlign` bails
  // out when the edge is unchanged, so a move within a card costs no render.
  const [align, setAlign] = useState<OverviewAlign>("center");
  const placeOverview = (event: React.PointerEvent | React.FocusEvent): void => {
    const card = event.currentTarget.getBoundingClientRect();
    setAlign(overviewAlign(card.top + card.height / 2, window.innerHeight));
  };
  const { kill, fork } = useWorkspaceActions(state.id);
  // Asked only while the menu is open, so a rail of rows costs no request.
  const repo = useWorkspaceRepo(state);
  const agents = useAgents(menuOpen ? repo : null);
  const targets = forkTargets(agents.data, state.agent_name);
  /** Fork onto `agentName`, or onto this workspace's own agent when none is named. */
  const forkOnto = (agentName?: string): void =>
    fork.mutate(agentName === undefined ? undefined : { agentName }, {
      onSuccess: (created) => router.push(`/w/${created.id}`),
    });
  const agentState = agentStateOf(row.workspace);
  const working = agentState === "working";
  const unread = useHasUnread(state.id, replyCount(row.workspace)) && !active;
  // Only a session stuck on a permission prompt keeps its mark after being
  // read. "Waiting for you" is nearly always a finished turn, so like an error
  // it is news once and clears with the unread responses.
  const blocking = agentState === "blocked";
  // One mark per row: the loader while working, else a dot in the claim's hue,
  // the same hue the overview paints that claim in.
  const dotTone: RailDotTone | null = !blocking && !unread ? null : railTone(agentState, phase);
  // Read, idle for over an hour and not open: the title steps back a tier.
  const quiet = dormant && !active && !working && dotTone === null;

  const openEditor = (field: WorkspaceEditField): void => {
    setEditField(field);
    setMenuOpen(false);
    setDialogOpen(true);
  };

  const stopMenuButtonNavigation = (event: React.SyntheticEvent): void => {
    event.stopPropagation();
  };

  return (
    <>
      <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
        <div
          className="rail-row group relative min-w-0 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-ring"
          data-testid="fleet-row"
          data-marquee-host
          data-workspace-id={state.id}
          data-selected={active ? "true" : "false"}
          data-pinned={pinned ? "true" : "false"}
          data-quiet={quiet ? "true" : "false"}
          onContextMenu={(event) => {
            event.preventDefault();
            event.stopPropagation();
            setMenuOpen(true);
          }}
        >
          <Tooltip>
            <TooltipTrigger asChild>
              <Link
                onPointerMove={placeOverview}
                onFocus={placeOverview}
                href={`/w/${state.id}`}
                aria-current={active ? "page" : undefined}
                aria-label={`${state.title}.${pinned ? " Pinned session." : ""}${unread ? " New responses." : ""} ${attentionLabel(agentState) ?? agentLabel(agentState)}. ${row.repoName}. ${state.agent_name}.`}
                className={cn(
                  // The options button only takes its room while it shows.
                  "flex min-h-8 min-w-0 items-center gap-2 py-1 pr-2.5 pl-2.5 focus-visible:outline-none group-focus-within:pr-10 group-hover:pr-10 group-has-[button[data-state=open]]:pr-10 [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:pr-14",
                  ROW_STATES,
                )}
              >
                {/* Every row leads with one mark, so titles indent under their
                    group heading: the loader while working, a filled dot for
                    what the session reports, a bare ring when it reports nothing. */}
                <span
                  aria-hidden
                  className="flex size-4 shrink-0 items-center justify-center"
                  data-testid="fleet-row-mark"
                  data-mark={working ? "working" : (dotTone ?? "none")}
                >
                  {working ? (
                    <WorkingMark />
                  ) : dotTone ? (
                    <UnreadDot className={railDotTone(dotTone)} />
                  ) : (
                    <CircleIcon className="size-2.5 text-content-tertiary opacity-60" />
                  )}
                </span>
                <LoopingText className="min-w-0 flex-1 text-sm text-content-primary">
                  {state.title}
                </LoopingText>
              </Link>
            </TooltipTrigger>
            <TooltipContent
              side="right"
              align={align}
              sideOffset={12}
              collisionPadding={OVERVIEW_COLLISION_PADDING}
              className="session-overview-tooltip"
            >
              <SessionOverview workspace={row.workspace} project={row.repoName} unread={unread} />
            </TooltipContent>
          </Tooltip>
          <DropdownMenuTrigger asChild>
            <TooltipIconButton
              tooltip="Workspace options"
              aria-label="Workspace options"
              className={cn(
                TRAILING,
                TRAILING_TARGET,
                "[@media(pointer:fine)]:opacity-0 [@media(pointer:fine)]:group-hover:opacity-100 [@media(pointer:fine)]:group-focus-within:opacity-100 [@media(pointer:fine)]:data-[state=open]:opacity-100",
              )}
              onClick={stopMenuButtonNavigation}
              onPointerDown={stopMenuButtonNavigation}
            >
              <MoreHorizontalIcon />
            </TooltipIconButton>
          </DropdownMenuTrigger>
        </div>
        <DropdownMenuContent align="end">
          <DropdownMenuItem asChild>
            <a href={`/w/${state.id}`} target="_blank" rel="noopener noreferrer">
              <ExternalLinkIcon aria-hidden />
              Open in new tab
            </a>
          </DropdownMenuItem>
          <DropdownMenuItem disabled={pinDisabled} onSelect={() => onPinChange(state.id, !pinned)}>
            {pinned ? <PinOffIcon aria-hidden /> : <PinIcon aria-hidden />}
            {pinned ? "Unpin session" : "Pin session"}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => openEditor("title")}>
            <PencilIcon aria-hidden />
            Rename…
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => openEditor("description")}>
            <FileTextIcon aria-hidden />
            Edit description…
          </DropdownMenuItem>
          <DropdownMenuSub>
            <DropdownMenuSubTrigger data-testid="fleet-row-fork">
              <GitForkIcon aria-hidden />
              Fork conversation
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent>
              <DropdownMenuLabel>Same agent</DropdownMenuLabel>
              <DropdownMenuItem
                disabled={fork.isPending}
                onSelect={() => forkOnto()}
                data-testid="fleet-row-fork-same"
              >
                {state.agent_name}
              </DropdownMenuItem>
              {targets.length > 0 ? (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuLabel>Another agent</DropdownMenuLabel>
                  {targets.map((agent) => (
                    <DropdownMenuItem
                      key={agent.name}
                      disabled={fork.isPending}
                      onSelect={() => forkOnto(agent.name)}
                      data-testid={`fleet-row-fork-to-${agent.name}`}
                    >
                      {agent.name}
                    </DropdownMenuItem>
                  ))}
                </>
              ) : null}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            variant="destructive"
            onSelect={() => {
              setMenuOpen(false);
              setKilling(true);
            }}
            data-testid="fleet-row-delete"
          >
            <Trash2Icon aria-hidden />
            Delete…
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <RenameWorkspaceDialog
        state={state}
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        initialFocus={editField}
      />
      <KillDialog
        state={state}
        open={killing}
        onOpenChange={setKilling}
        pending={kill.isPending}
        onConfirm={(deleteBranch) =>
          kill.mutate(
            { deleteBranch },
            {
              onSuccess: () => {
                setKilling(false);
                if (active) router.replace(launchHref);
              },
            },
          )
        }
      />
    </>
  );
// Flattening a new snapshot recreates row wrappers even when their contents are unchanged.
}, (previous, next) =>
  previous.row.workspace === next.row.workspace &&
  previous.row.repoName === next.row.repoName &&
  previous.row.repoRoot === next.row.repoRoot &&
  previous.row.node === next.row.node &&
  previous.active === next.active &&
  previous.launchHref === next.launchHref &&
  previous.pinned === next.pinned &&
  previous.dormant === next.dormant &&
  previous.pinDisabled === next.pinDisabled &&
  previous.onPinChange === next.onPinChange,
);

/** Loading rows are title bars at the row's own height, without shadcn's randomized sidebar skeleton. */
function FleetSkeleton(): React.ReactNode {
  return (
    <div
      className="flex flex-col gap-3"
      role="status"
      aria-label="Loading workspaces"
    >
      {["w-2/3", "w-1/2", "w-3/4", "w-2/5", "w-3/5"].map((width) => (
        <div key={width} className="flex min-h-8 items-center">
          <Skeleton className={cn("h-4", width)} />
        </div>
      ))}
    </div>
  );
}
