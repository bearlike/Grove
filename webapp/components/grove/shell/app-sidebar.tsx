"use client";

import { useSyncExternalStore, type MouseEvent as ReactMouseEvent } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { PanelLeftIcon, SearchIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { ScannedTextScope } from "@/components/grove/overflow-text";
import { RAIL_ITEMS, type NavItem } from "@/components/grove/shell/nav";
import { FleetTree, type FleetStream } from "@/components/grove/fleet";
import { activeFilterCount } from "@/components/grove/fleet/filter";
import type { ProjectContextController } from "@/components/grove/fleet/project-context";
import type { FleetSearchController } from "@/components/grove/fleet/fleet-palette";
import { AccountMenu } from "@/components/grove/account";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { hoverRail, useSidebarUi } from "@/components/grove/shell/sidebar-state";

/** The rail's two renderings share shell-owned search state but keep their own scanned-text scope. */
export function AppSidebar({
  collapsed,
  stream,
  project,
  search,
  onOpenSearch,
  fleetAttention = 0,
  inboxUnread = 0,
  usageAttention = 0,
  headerAction,
}: {
  collapsed: boolean;
  stream: FleetStream;
  project: ProjectContextController;
  search: FleetSearchController;
  onOpenSearch(event: ReactMouseEvent<HTMLButtonElement>): void;
  /** Workspaces needing human attention (waiting, blocked, or errored); shown on Fleet only when > 0. */
  fleetAttention?: number;
  /** Unread conversations in Inbox; shown on Inbox only when > 0. */
  inboxUnread?: number;
  /** Subscription accounts at/near limit or stale; shown on Usage only when > 0. */
  usageAttention?: number;
  /** The mobile sheet's native close control belongs in this band, not a full-height gutter. */
  headerAction?: React.ReactNode;
}): React.ReactNode {
  const pathname = usePathname();
  const activeFilters = activeFilterCount(search.filter);
  const searchTooltip = activeFilters > 0
    ? `Search workspaces (${activeFilters} filters active)`
    : "Search workspaces";

  return (
    <ScannedTextScope>
      <div
        data-testid="sidebar-brand-header"
        className={cn(
          "workspace-header shell-rail-band flex shrink-0 items-center gap-2",
          "border-b border-transparent",
          collapsed ? "px-2 [@media(pointer:coarse)]:px-0.5" : "px-4",
        )}
      >
        {/* The shell's fixed RailToggle floats over this slot. */}
        <RailToggleSlot />
        {collapsed ? null : (
          <Link href="/" className="min-w-0 flex-1 whitespace-nowrap text-sm font-normal" aria-label="Grove">
            <span className="rail-wordmark">Grove</span>
          </Link>
        )}
        {headerAction}
      </div>

      <div className={cn("relative isolate flex min-h-0 flex-1 overflow-hidden", !collapsed && "rail-scroll-depth")}>
        <FleetTree
          collapsed={collapsed}
          stream={stream}
          project={project}
          search={search}
          nav={
            <>
              <SearchRow
                collapsed={collapsed}
                tooltip={searchTooltip}
                filtered={activeFilters > 0}
                onClick={onOpenSearch}
              />
              {RAIL_ITEMS.map((item) => (
                <NavRow
                  key={item.href}
                  item={item}
                  collapsed={collapsed}
                  active={pathname.startsWith(item.href)}
                  badge={
                    item.href === "/fleet"
                      ? fleetAttention
                      : item.href === "/inbox"
                        ? inboxUnread
                        : item.href === "/usage"
                          ? usageAttention
                          : 0
                  }
                  badgeUnit={item.href === "/inbox" ? "unread" : "need attention"}
                />
              ))}
            </>
          }
        />
      </div>

      <div
        className={cn(
          "flex shrink-0 flex-col border-t",
          collapsed ? "p-2 [@media(pointer:coarse)]:px-0.5" : "px-1.5 py-3",
        )}
      >
        <AccountMenu collapsed={collapsed} />
      </div>
    </ScannedTextScope>
  );
}

/** One target and offset for the fixed toggle and both header slots. */
const RAIL_TOGGLE_BOX = "header-toggle rail-toggle-box shrink-0";

/**
 * Room for the toggle in a band's flow: the rail's band while open, the page
 * header while closed, so the title beside it lands in the same place. Desktop only.
 */
export function RailToggleSlot(): React.ReactNode {
  return <span aria-hidden data-rail-toggle-slot className={cn(RAIL_TOGGLE_BOX, "hidden md:block")} />;
}

/**
 * ONE toggle at ONE fixed point: it belongs to the rail's band while the rail is
 * open and to the page header once the rail has slid away, without moving. The
 * header's slot is inset to land under it (`--rail-toggle-inset`).
 * The shell positions it over the row's top-left corner; below `md` the rail is a sheet.
 * Resting a mouse on it while the rail is away floats the rail over the page
 * (`peek`); clicking then opens it for good.
 */
export function RailToggle(): React.ReactNode {
  const collapsed = useSidebarUi((state) => state.collapsed);
  const toggleCollapsed = useSidebarUi((state) => state.toggleCollapsed);
  return (
    <div className="workspace-header shell-rail-band shell-rail-toggle pointer-events-none absolute top-0 left-0 z-40 hidden items-center border-b border-transparent pl-4 md:flex">
      <TooltipIconButton
        variant="ghost"
        size="icon"
        tooltip={collapsed ? "Show sidebar" : "Hide sidebar"}
        side="bottom"
        aria-expanded={!collapsed}
        onClick={toggleCollapsed}
        // A mouse only: a touch has no hover, and its tap is the click.
        // Leaving is the shell's call: it watches where the pointer goes.
        onPointerEnter={(event) => { if (event.pointerType === "mouse") hoverRail(true); }}
        className={cn(RAIL_TOGGLE_BOX, "pointer-events-auto")}
        data-testid="shell-sidebar-toggle"
      >
        <PanelLeftIcon className="header-panel-icon size-4" />
      </TooltipIconButton>
    </div>
  );
}

/** The geometry every row under New workspace shares, so the column reads as one list. */
function navRowClass(collapsed: boolean): string {
  return cn(
    "min-h-[28px] min-w-[28px] justify-start overflow-hidden font-normal transition-all duration-200 [@media(pointer:coarse)]:min-h-[44px] [@media(pointer:coarse)]:min-w-[44px]",
    collapsed
      ? "h-8 w-8 gap-0 px-2 has-[>svg]:px-2"
      : "h-8 w-full gap-2 px-2.5 has-[>svg]:px-2.5",
  );
}

/** Whether this is an Apple keyboard; false on the server, so a hint renders only after mount. */
function useApplePlatform(): boolean | null {
  return useSyncExternalStore(
    () => () => {},
    () => /Mac|iPhone|iPad/.test(navigator.platform),
    () => null,
  );
}

/**
 * A row's keyboard shortcut, in the platform's own notation, at the row's
 * trailing edge, its last glyph under the filter icon above.
 * Hidden on a collapsed rail and for a finger, which has no keys to press.
 */
function ShortcutHint({ collapsed, shift = false }: { collapsed: boolean; shift?: boolean }): React.ReactNode {
  const apple = useApplePlatform();
  if (collapsed || apple === null) return null;
  return (
    <kbd
      aria-hidden
      className="ms-auto inline-flex shrink-0 gap-[0.3em] font-sans text-xs text-content-tertiary [@media(pointer:coarse)]:hidden"
      data-testid="rail-shortcut"
    >
      {(apple ? [shift && "⇧", "⌘", "K"] : ["Ctrl", shift && "Shift", "K"]).filter(Boolean).map((key) => (
        <span key={key as string}>{key}</span>
      ))}
    </kbd>
  );
}

function NavLabel({ collapsed, children }: { collapsed: boolean; children: string }): React.ReactNode {
  return (
    <span
      className={cn(
        "overflow-hidden whitespace-nowrap transition-all duration-200",
        collapsed ? "max-w-0 opacity-0" : "max-w-32 opacity-100",
      )}
    >
      {children}
    </span>
  );
}

/** Search is an action, not a route: the same row as a destination, opening the command dialog. */
function SearchRow({
  collapsed,
  tooltip,
  filtered,
  onClick,
}: {
  collapsed: boolean;
  tooltip: string;
  /** Filters are narrowing the list, which the tooltip then says even when expanded. */
  filtered: boolean;
  onClick(event: ReactMouseEvent<HTMLButtonElement>): void;
}): React.ReactNode {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          aria-label="Search workspaces"
          aria-keyshortcuts="Meta+K Control+K"
          onClick={onClick}
          className={navRowClass(collapsed)}
          data-active={filtered}
          data-testid="sidebar-search-trigger"
        >
          <SearchIcon className="size-4" />
          <NavLabel collapsed={collapsed}>Search</NavLabel>
          <ShortcutHint collapsed={collapsed} />
        </Button>
      </TooltipTrigger>
      {collapsed || filtered ? <TooltipContent side="right">{tooltip}</TooltipContent> : null}
    </Tooltip>
  );
}

/** One destination, sharing the list rows' geometry so the rail reads as one column. */
function NavRow({
  item,
  collapsed,
  active,
  badge = 0,
  badgeUnit = "need attention",
}: {
  item: NavItem;
  collapsed: boolean;
  active: boolean;
  /** Attention or unread count; rendered only when > 0 so calm state stays quiet. */
  badge?: number;
  /** Accessible phrasing paired with the count. */
  badgeUnit?: string;
}): React.ReactNode {
  const { href, label, icon: Icon } = item;
  const row = (
    <Button
      asChild
      variant={active ? "secondary" : "ghost"}
      size="sm"
      className={navRowClass(collapsed)}
    >
      <Link
        href={href}
        aria-label={badge > 0 ? `${label} (${badge} ${badgeUnit})` : label}
        aria-keyshortcuts={href === "/fleet" ? "Meta+Shift+K Control+Shift+K" : undefined}
        data-testid={`rail-nav-${label.toLowerCase()}`}
      >
        <Icon className="size-4" />
        <NavLabel collapsed={collapsed}>{label}</NavLabel>
        {!collapsed && badge > 0 ? (
          <span
            className="bg-warning/15 text-warning ms-auto me-1 inline-flex h-[1.125rem] min-w-[1.125rem] shrink-0 items-center justify-center rounded-full px-1 text-xs leading-none font-medium tabular-nums"
            data-testid={`rail-nav-${label.toLowerCase()}-badge`}
          >
            {badge}
          </span>
        ) : href === "/fleet" ? (
          <ShortcutHint collapsed={collapsed} shift />
        ) : null}
      </Link>
    </Button>
  );

  return (
    <Tooltip>
      <TooltipTrigger asChild>{row}</TooltipTrigger>
      {collapsed ? (
        <TooltipContent side="right">{label}</TooltipContent>
      ) : null}
    </Tooltip>
  );
}
