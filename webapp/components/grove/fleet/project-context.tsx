"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { CheckIcon, ChevronsUpDownIcon, FolderGit2Icon, FolderPlusIcon } from "lucide-react";

import { useAddProjectUi } from "@/components/grove/projects/add-project-store";
import { Button } from "@/components/ui/button";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { nodeKey } from "@/lib/grove/api";
import type { FleetRow, ProjectGroup } from "./types";

const PROJECT_CONTEXT_STORAGE_KEY = "grove.fleet.project-context";

export type ProjectContext =
  | { readonly kind: "all" }
  | { readonly kind: "selected"; readonly cwd: string; readonly project: ProjectGroup }
  | { readonly kind: "missing"; readonly cwd: string };

/**
 * A project's identity in the rail's scope control: its `cwd`, qualified by the
 * node that holds it. A project on this daemon keeps the bare `cwd`, so a scope
 * saved before a fleet could span nodes still resolves.
 */
export function projectId(project: ProjectGroup): string {
  return nodeKey(project.node, project.cwd);
}

/** Resolves a saved project identity without treating a missing project as All. */
export function projectContextOf(
  selectedProjectCwd: string | null,
  projects: readonly ProjectGroup[],
): ProjectContext {
  if (selectedProjectCwd === null) return { kind: "all" };
  const project = projects.find((candidate) => projectId(candidate) === selectedProjectCwd);
  return project
    ? { kind: "selected", cwd: selectedProjectCwd, project }
    : { kind: "missing", cwd: selectedProjectCwd };
}

/**
 * Narrows an already-sorted fleet by the selected snapshot group's membership.
 *
 * `repo_root` would combine sibling configured projects that share a repository;
 * the daemon already files each workspace under one `ProjectGroupView`, so its
 * workspace ids are the only scope that preserves that configured identity.
 */
export function scopeFleetRows(
  rows: readonly FleetRow[],
  context: ProjectContext,
): FleetRow[] {
  if (context.kind === "all") return [...rows];
  if (context.kind === "missing") return [];
  const ids = new Set(context.project.workspaces.map((workspace) => workspace.state.id));
  return rows.filter(
    (row) =>
      ids.has(row.workspace.state.id) &&
      row.projectKey === nodeKey(context.project.node, context.project.repo_root),
  );
}

/** The existing landing route, optionally seeded with one configured project identity. */
export function projectLaunchHref(context: ProjectContext): string {
  if (context.kind !== "selected") return "/";
  const query = new URLSearchParams({ project: context.project.cwd });
  if (context.project.node) query.set("node", context.project.node);
  return `/?${query}`;
}

/**
 * Where a reader goes once this workspace is gone: a new one in the SAME project.
 *
 * Null when the snapshot does not file the workspace under any project, so a
 * caller can keep the answer it computed while the workspace still existed —
 * after a kill the snapshot drops the row, and asking then would say "/".
 */
export function workspaceLaunchHref(
  projects: readonly ProjectGroup[],
  workspaceId: string,
): string | null {
  const project = projects.find((candidate) =>
    candidate.workspaces.some((workspace) => workspace.state.id === workspaceId),
  );
  return project ? projectLaunchHref({ kind: "selected", cwd: projectId(project), project }) : null;
}

function pathParts(path: string): string[] {
  return path.split("/").filter(Boolean);
}

function shortestDistinctSuffix(path: string, peers: readonly string[]): string {
  const parts = pathParts(path);
  for (let width = 1; width <= parts.length; width += 1) {
    const suffix = parts.slice(-width).join("/");
    if (peers.filter((peer) => pathParts(peer).slice(-width).join("/") === suffix).length === 1) {
      return suffix;
    }
  }
  return parts.join("/");
}

/** A visible name and, only where necessary, a non-absolute configured identity. */
export function projectContextLabel(
  project: ProjectGroup,
  projects: readonly ProjectGroup[],
): string {
  const peers = projects.filter((candidate) => candidate.repo_name === project.repo_name);
  if (peers.length === 1) return project.repo_name;
  // One repository on several nodes is told apart by the node, which is the
  // fact that differs; a path suffix is for siblings on one machine.
  const here = peers.filter((peer) => (peer.node ?? null) === (project.node ?? null));
  const where = here.length === 1 ? "" : ` — ${shortestDistinctSuffix(project.cwd, here.map((peer) => peer.cwd))}`;
  return project.node ? `${project.repo_name}${where} on ${project.node}` : `${project.repo_name}${where}`;
}

function contextLabel(context: ProjectContext, projects: readonly ProjectGroup[]): string {
  if (context.kind === "all") return "All projects";
  if (context.kind === "missing") return "Project unavailable";
  return projectContextLabel(context.project, projects);
}

function projectOptionValue(project: ProjectGroup, projects: readonly ProjectGroup[]): string {
  return `${projectContextLabel(project, projects)} ${project.cwd}`;
}

function readStoredProject(): string | null {
  try {
    const value = window.sessionStorage.getItem(PROJECT_CONTEXT_STORAGE_KEY);
    return value === null || value === "" ? null : value;
  } catch {
    return null;
  }
}

function writeStoredProject(cwd: string | null): void {
  try {
    if (cwd === null) window.sessionStorage.removeItem(PROJECT_CONTEXT_STORAGE_KEY);
    else window.sessionStorage.setItem(PROJECT_CONTEXT_STORAGE_KEY, cwd);
  } catch {
    // Context is a visit convenience; a storage refusal must leave the rail usable.
  }
}

export interface ProjectContextController {
  readonly selectedProjectCwd: string | null;
  readonly context: ProjectContext;
  readonly selectedProject: ProjectGroup | null;
  readonly selectProject: (cwd: string | null) => void;
}

/** Visit-scoped rail context; server data stays in the fleet query cache. */
export function useProjectContext(
  projects: readonly ProjectGroup[],
): ProjectContextController {
  const [selectedProjectCwd, setSelectedProjectCwd] = useState<string | null>(null);
  const restored = useRef(false);

  useEffect(() => {
    if (restored.current) return;
    restored.current = true;
    setSelectedProjectCwd(readStoredProject());
  }, []);

  const selectProject = useCallback((cwd: string | null) => {
    setSelectedProjectCwd(cwd);
    writeStoredProject(cwd);
  }, []);
  const context = useMemo(
    () => projectContextOf(selectedProjectCwd, projects),
    [projects, selectedProjectCwd],
  );

  return {
    selectedProjectCwd,
    context,
    selectedProject: context.kind === "selected" ? context.project : null,
    selectProject,
  };
}

/** Native searchable project selector for the sidebar's visit-scoped context. */
export function ProjectContextPicker({
  projects,
  context,
  onSelect,
  status = "ready",
}: {
  readonly projects: readonly ProjectGroup[];
  readonly context: ProjectContext;
  readonly onSelect: (cwd: string | null) => void;
  readonly status?: "ready" | "loading" | "error";
}): React.ReactNode {
  const [open, setOpen] = useState(false);
  const openWizard = useAddProjectUi((state) => state.openWizard);
  const listId = useId();
  const trigger = useRef<HTMLButtonElement | null>(null);
  const label = status === "loading" && context.kind === "missing"
    ? "Loading projects"
    : contextLabel(context, projects);
  const options = useMemo(
    () => projects.map((project) => ({ project, label: projectContextLabel(project, projects) })),
    [projects],
  );
  const choose = (cwd: string | null): void => {
    onSelect(cwd);
    setOpen(false);
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          ref={trigger}
          variant="outline"
          size="sm"
          role="combobox"
          aria-label="Project context"
          aria-expanded={open}
          aria-controls={listId}
          data-testid="rail-project-context"
          // Match the action row while retaining the touch target. Transparent
          // with the resting control edge, like every other rail control: the
          // vendored outline's dark `bg-input/30` made this the brightest fill
          // in the rail, above the selected row it merely filters.
          className="bg-transparent dark:bg-transparent border-edge-control h-6 min-h-[24px] w-full justify-start gap-1.5 px-2 text-sm [@media(pointer:coarse)]:min-h-11"
        >
          <FolderGit2Icon className="size-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1 truncate text-left">{label}</span>
          <ChevronsUpDownIcon className="size-3.5 shrink-0 text-content-tertiary" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="w-72 p-0"
        onEscapeKeyDown={() => trigger.current?.focus()}
      >
        <Command>
          <CommandInput placeholder="Search projects" aria-label="Search projects" />
          <CommandList id={listId}>
            <CommandEmpty>No projects match that search.</CommandEmpty>
            <CommandGroup heading="Project context">
              <CommandItem
                value="All projects"
                onSelect={() => choose(null)}
                className="min-h-[28px] [@media(pointer:coarse)]:min-h-11"
              >
                <FolderGit2Icon aria-hidden />
                <span>All projects</span>
                {context.kind === "all" ? <CheckIcon className="ml-auto" aria-hidden /> : null}
              </CommandItem>
              {options.map(({ project, label: optionLabel }) => {
                const selected = context.kind === "selected" && context.cwd === projectId(project);
                return (
                  <CommandItem
                    key={projectId(project)}
                    value={projectOptionValue(project, projects)}
                    onSelect={() => choose(projectId(project))}
                    className="min-h-[28px] [@media(pointer:coarse)]:min-h-11"
                  >
                    <FolderGit2Icon aria-hidden />
                    <span className="truncate">{optionLabel}</span>
                    {selected ? <CheckIcon className="ml-auto" aria-hidden /> : null}
                  </CommandItem>
                );
              })}
            </CommandGroup>
            {status === "loading" && projects.length === 0 ? (
              <p role="status" className="px-3 py-2 text-xs text-content-tertiary">
                Loading projects…
              </p>
            ) : null}
            {status === "error" ? (
              <p role="status" className="px-3 py-2 text-xs text-content-tertiary">
                Projects could not be refreshed. All projects remains available.
              </p>
            ) : null}
            {status === "ready" && projects.length === 0 ? (
              <p role="status" className="px-3 py-2 text-xs text-content-tertiary">
                No projects are configured.
              </p>
            ) : null}
          </CommandList>
          {/*
            Outside the list on purpose: cmdk filters what is inside it, so a
            search for a project that does not exist yet must still leave the
            way to add one.
          */}
          <div className="border-t p-1">
            <Button
              variant="ghost"
              size="sm"
              className="min-h-[28px] w-full justify-start gap-1.5 text-sm [@media(pointer:coarse)]:min-h-11"
              data-testid="project-context-add"
              onClick={() => {
                setOpen(false);
                // The new project becomes the rail's context, so the reader
                // lands looking at what they just added.
                openWizard({ onAdded: ({ cwd }) => onSelect(cwd) });
              }}
            >
              <FolderPlusIcon className="size-[1em] shrink-0" aria-hidden />
              <span>Add project…</span>
            </Button>
          </div>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
