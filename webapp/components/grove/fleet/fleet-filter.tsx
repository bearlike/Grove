"use client";

import {
  BellRingIcon,
  FoldHorizontalIcon,
  FolderTreeIcon,
  ListFilterIcon,
  UsersIcon,
} from "lucide-react";

import type { LucideIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  activeFilterCount,
  NO_FILTER,
  type FleetFacets,
  type FleetFilter,
} from "./filter";
import { HOST_GLYPH, NODE_GLYPH } from "@/components/grove/entity";
import { agentGlyph, agentLabel, runtimeGlyph, runtimeLabel } from "./tokens";
import type { AgentState, Runtime } from "./types";

/** Project hide sets belong to the dashboard, not beside a project scope control. */
export function showsProjectHideControls(
  variant: "sidebar" | "fleet",
  facets: FleetFacets,
): boolean {
  return variant === "fleet" && facets.projects.length > 1;
}

/** The fleet's one organizing instrument and its reachable clear path. */
export function FleetFilterMenu({
  filter,
  onFilterChange,
  facets,
  variant = "fleet",
}: {
  filter: FleetFilter;
  onFilterChange: (filter: FleetFilter) => void;
  facets: FleetFacets;
  /** The rail has one real compact consumer; the dashboard keeps its labelled toolbar control. */
  variant?: "sidebar" | "fleet";
}): React.ReactNode {
  const active = activeFilterCount(filter);
  const compact = variant === "sidebar";

  const toggleState = (state: AgentState): void =>
    onFilterChange({
      ...filter,
      hiddenStates: filter.hiddenStates.includes(state)
        ? filter.hiddenStates.filter((held) => held !== state)
        : [...filter.hiddenStates, state],
    });

  const toggleProject = (key: string): void =>
    onFilterChange({ ...filter, hiddenProjects: toggled(filter.hiddenProjects, key) });

  const toggleNode = (node: string): void =>
    onFilterChange({ ...filter, hiddenNodes: toggled(filter.hiddenNodes, node) });

  const toggleRuntime = (runtime: Runtime): void =>
    onFilterChange({ ...filter, hiddenRuntimes: toggled(filter.hiddenRuntimes, runtime) });

  return (
    <DropdownMenu>
      <TooltipProvider delayDuration={0}>
        <Tooltip>
          <TooltipTrigger asChild>
            <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          // In the rail it sits in the rows' trailing column, borderless like the "+" below it.
          className={compact ? "mr-0.5 size-7 min-h-[28px] min-w-[28px] px-1.5 text-content-tertiary hover:text-content-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11" : "h-7 shrink-0 gap-1.5 px-2"}
          aria-label={
            filter.groupBy === "project"
              ? "Filter workspaces, grouped by project"
              : active > 0
                ? `Filter workspaces (${active} active)`
                : "Filter workspaces"
          }
          data-testid="fleet-filter-trigger"
          data-active={active > 0}
        >
          <ListFilterIcon className={compact ? "size-4" : "size-3.5"} aria-hidden />
          {compact ? null : <span className="text-xs">Filters</span>}
          {active > 0 ? (
            <Badge variant="secondary" className="px-1 text-xs tabular-nums">
              {active}
            </Badge>
          ) : null}
        </Button>
            </DropdownMenuTrigger>
          </TooltipTrigger>
          <TooltipContent>{active > 0 ? `Filter workspaces (${active} active)` : "Filter workspaces"}</TooltipContent>
        </Tooltip>
      </TooltipProvider>

      <DropdownMenuContent
        align="start"
        className="max-h-[28rem] w-64 overflow-y-auto"
        data-testid="fleet-filter-menu"
      >
        <DropdownMenuLabel>Arrange</DropdownMenuLabel>
        <FilterCheckbox
          checked={filter.groupBy === "project"}
          onCheckedChange={() =>
            onFilterChange({
              ...filter,
              groupBy: filter.groupBy === "project" ? "none" : "project",
            })
          }
          testId="fleet-filter-group-project"
          icon={FolderTreeIcon}
        >
          Group by project
        </FilterCheckbox>
        {variant === "fleet" ? (
          <FilterCheckbox
            checked={filter.foldEmpty}
            onCheckedChange={() => onFilterChange({ ...filter, foldEmpty: !filter.foldEmpty })}
            testId="fleet-filter-fold-empty"
            icon={FoldHorizontalIcon}
          >
            Fold empty columns
          </FilterCheckbox>
        ) : null}

        <DropdownMenuSeparator />
        <DropdownMenuLabel>Filter</DropdownMenuLabel>
        <FilterCheckbox
          checked={filter.everyone}
          onCheckedChange={() => onFilterChange({ ...filter, everyone: !filter.everyone })}
          testId="fleet-filter-everyone"
          icon={UsersIcon}
        >
          Everyone&apos;s workspaces
        </FilterCheckbox>
        <FilterCheckbox
          checked={filter.attentionOnly}
          onCheckedChange={() =>
            onFilterChange({ ...filter, attentionOnly: !filter.attentionOnly })
          }
          count={facets.attention}
          testId="fleet-filter-attention"
          icon={BellRingIcon}
        >
          Needs attention
        </FilterCheckbox>

        {facets.states.length > 0 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Agent state</DropdownMenuLabel>
            {facets.states.map(({ state, count }) => (
              <FilterCheckbox
                key={state}
                checked={!filter.hiddenStates.includes(state)}
                onCheckedChange={() => toggleState(state)}
                count={count}
                testId={`fleet-filter-state-${state}`}
                icon={agentGlyph(state)}
              >
                <span className="truncate">{agentLabel(state)}</span>
              </FilterCheckbox>
            ))}
          </>
        ) : null}

        {/* One machine is not a choice, so the fleet names its nodes only when
            it spans more than one. */}
        {facets.nodes.length > 1 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Node</DropdownMenuLabel>
            {facets.nodes.map(({ node, host, count }) => (
              <FilterCheckbox
                key={node}
                checked={!filter.hiddenNodes.includes(node)}
                onCheckedChange={() => toggleNode(node)}
                count={count}
                testId={`fleet-filter-node-${node}`}
                icon={host ? HOST_GLYPH : NODE_GLYPH}
              >
                <span className="truncate">{node}</span>
              </FilterCheckbox>
            ))}
          </>
        ) : null}

        {facets.runtimes.length > 0 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Runtime</DropdownMenuLabel>
            {facets.runtimes.map(({ runtime, count }) => (
              <FilterCheckbox
                key={runtime}
                checked={!filter.hiddenRuntimes.includes(runtime)}
                onCheckedChange={() => toggleRuntime(runtime)}
                count={count}
                testId={`fleet-filter-runtime-${runtime}`}
                icon={runtimeGlyph(runtime)}
              >
                <span className="truncate">{runtimeLabel(runtime)}</span>
              </FilterCheckbox>
            ))}
          </>
        ) : null}

        {showsProjectHideControls(variant, facets) ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Project</DropdownMenuLabel>
            {facets.projects.map(({ key, repoName, node, count }) => (
              <FilterCheckbox
                key={key}
                checked={!filter.hiddenProjects.includes(key)}
                onCheckedChange={() => toggleProject(key)}
                count={count}
                testId={`fleet-filter-project-${key}`}
              >
                <span className="truncate">{node === null ? repoName : `${repoName} on ${node}`}</span>
              </FilterCheckbox>
            ))}
          </>
        ) : null}

        {active > 0 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={() =>
                onFilterChange({
                  ...NO_FILTER,
                  query: filter.query,
                  groupBy: filter.groupBy,
                  foldEmpty: filter.foldEmpty,
                })
              }
              data-testid="fleet-filter-clear"
            >
              Clear filters
            </DropdownMenuItem>
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** A hide set with `value` flipped: in if it was out, out if it was in. */
function toggled<T>(held: readonly T[], value: T): T[] {
  return held.includes(value) ? held.filter((other) => other !== value) : [...held, value];
}

/** A persistent native menu checkbox with the fleet's count and mark slots. */
function FilterCheckbox({
  checked,
  onCheckedChange,
  count,
  testId,
  icon: Icon,
  children,
}: {
  checked: boolean;
  onCheckedChange: () => void;
  count?: number;
  testId: string;
  icon?: LucideIcon;
  children: React.ReactNode;
}): React.ReactNode {
  return (
    <DropdownMenuCheckboxItem
      checked={checked}
      onCheckedChange={onCheckedChange}
      onSelect={(event) => event.preventDefault()}
      data-testid={testId}
    >
      {Icon ? (
        <Icon className="size-3.5 shrink-0 text-content-tertiary" aria-hidden />
      ) : null}
      {children}
      {count === undefined ? null : (
        <span className="ml-auto text-xs text-muted-foreground tabular-nums">
          {count}
        </span>
      )}
    </DropdownMenuCheckboxItem>
  );
}
