"use client";

import { useEffect, useMemo, useRef, type ReactNode } from "react";
import { useSearchParams } from "next/navigation";
import { FolderGit2Icon, FolderPlusIcon } from "lucide-react";

import { ModelMenuCurrent, ModelMenuRule } from "@/components/grove/model-menu";
import { LaunchPill, LaunchPillMenu, type LaunchPillOption } from "../control-pill";
import { BranchPill, PLACEMENTS } from "./branch-pill";
import { useLaunchControls, useLaunchProblem, type LaunchValues } from "../launch-state";
import { useFleetStream } from "@/components/grove/fleet/use-fleet";
import { useAddProjectUi } from "@/components/grove/projects/add-project-store";
import { Button } from "@/components/ui/button";

const LAST_PROJECT_STORAGE_KEY = "grove.launch.last-project";
/** The link parameter naming a project's host, beside `project`; absent means this daemon. */
export const NODE_PARAM = "node";

type ProjectChoice = {
  /** The host that holds the checkout; `null` is the daemon this app talks to. */
  readonly node: string | null;
  readonly repoRoot: string;
  readonly cwd: string;
  readonly label: string;
};

type ProjectSelection = Pick<ProjectChoice, "node" | "repoRoot" | "cwd">;

interface LaunchProjectResolution {
  readonly choices: readonly ProjectChoice[];
  readonly requestedCwd: string | null;
  /** The host a link named with its project; `null` is this daemon, as in a link that names none. */
  readonly requestedNode?: string | null;
  readonly remembered: ProjectChoice | null;
}

/** One listed project as the draft holds it. A path is unique on its host only, so the host rides along. */
export function projectChoice(project: {
  readonly node?: string | null;
  readonly repo_root: string;
  readonly cwd: string;
  readonly repo_name: string;
}): ProjectChoice {
  return {
    node: project.node ?? null,
    repoRoot: project.repo_root,
    cwd: project.cwd,
    label: project.repo_name,
  };
}

/** Resolves a live launch project without turning an unavailable URL into a display value. */
export function resolveLaunchProject({
  choices,
  requestedCwd,
  requestedNode = null,
  remembered,
}: LaunchProjectResolution): ProjectChoice | null {
  if (choices.length === 0) return null;
  return choices.find((choice) => choice.cwd === requestedCwd && choice.node === requestedNode)
    ?? choices.find(
      (choice) =>
        choice.node === (remembered?.node ?? null) &&
        choice.repoRoot === remembered?.repoRoot &&
        choice.cwd === remembered?.cwd,
    )
    ?? choices[0]
    ?? null;
}

/**
 * A project switch clears a prior directory choice from another repo.
 *
 * `projectCwd` holds ONLY what the user picked, and is cleared to `null` here
 * for every project — a path from the old repo is meaningless under the new
 * one. The project's own directory is remembered separately as
 * `selectedProjectCwd`, which is its identity rather than a form value.
 *
 * Keeping those two apart is what lets `buildCreateRequest` follow the same
 * `touched` convention as every other field: an untouched pill sends nothing
 * and the engine resolves the repo's own `agent_cwds.default`. Seeding the
 * project's path into `projectCwd` instead would look identical on screen and
 * silently make that default unreachable, since the engine only consults it
 * when nothing was specified.
 */
export function projectSelectionValues(
  project: ProjectSelection,
): Pick<LaunchValues, "node" | "repoRoot" | "projectCwd" | "selectedProjectCwd"> {
  return {
    node: project.node,
    repoRoot: project.repoRoot,
    projectCwd: null,
    selectedProjectCwd: project.cwd,
  };
}

function rememberedProject(): ProjectChoice | null {
  if (typeof window === "undefined") return null;
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(LAST_PROJECT_STORAGE_KEY) ?? "null");
    if (
      typeof value === "object" &&
      value !== null &&
      "repoRoot" in value &&
      "cwd" in value &&
      typeof value.repoRoot === "string" &&
      typeof value.cwd === "string"
    ) {
      // `node` is absent on a preference saved before a fleet could span hosts.
      const node = "node" in value && typeof value.node === "string" ? value.node : null;
      return { node, repoRoot: value.repoRoot, cwd: value.cwd, label: "" };
    }
  } catch {
    // An older or malformed preference is no preference at all.
  }
  return null;
}

function rememberProject(project: ProjectChoice): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      LAST_PROJECT_STORAGE_KEY,
      JSON.stringify({ node: project.node, repoRoot: project.repoRoot, cwd: project.cwd }),
    );
  } catch {
    // Retaining an answer is a convenience; storage refusal must not block launch.
  }
}

/**
 * Project and placement in ONE control, the way model and effort are: the
 * closed pill names both, and its menu holds a Project row and a Placement row.
 * The seeding effects live here, in the always-mounted pill, because the rows
 * mount only while the menu is open.
 */
export function ProjectPill(): ReactNode {
  const { values, seed, set } = useLaunchControls();
  const placementProblem = useLaunchProblem("branchMode");
  const openWizard = useAddProjectUi((state) => state.openWizard);
  const stream = useFleetStream();
  const search = useSearchParams();
  const restoredProject = useRef<ProjectChoice | null | undefined>(undefined);
  const seededProject = useRef<string | null | undefined>(undefined);
  const everyProject = stream.snapshot?.projects ?? [];
  // The picker lists the draft's own host: a path names a checkout on one
  // machine, and the host pill beside this one is where the machine changes.
  // Resolution below still reads every host, so a link or a remembered choice
  // can land on any of them.
  const projects = useMemo(
    () => everyProject.filter((project) => (project.node ?? null) === values.node),
    [everyProject, values.node],
  );
  const options = useMemo<readonly LaunchPillOption[]>(
    () =>
      projects.map((project) => ({
        id: project.cwd,
        label: project.repo_name,
        description: project.cwd,
        keywords: [project.repo_root, project.cwd],
      })),
    [projects],
  );
  const choices = useMemo<readonly ProjectChoice[]>(
    () => everyProject.map(projectChoice),
    [everyProject],
  );
  const loading = stream.isPending && stream.snapshot === undefined;
  const disabledReason = loading
    ? undefined
    : choices.length === 0
      ? "No projects registered"
      : undefined;
  useEffect(() => {
    const requestedCwd = search.get("project");
    const requestedNode = search.get(NODE_PARAM);
    if (seededProject.current === requestedCwd || choices.length === 0) return;
    seededProject.current = requestedCwd;
    const selected = choices.find(
      (choice) => choice.cwd === requestedCwd && choice.node === requestedNode,
    );
    // Seeding preserves a draft and explicit controls; an unknown URL value is
    // deliberately ignored instead of selecting the first project.
    if (selected) seed(projectSelectionValues(selected));
  }, [choices, search, seed]);

  useEffect(() => {
    if (restoredProject.current === undefined) restoredProject.current = rememberedProject();
    const requestedCwd = search.get("project");
    const requestedNode = search.get(NODE_PARAM);
    const requestedProject = choices.find(
      (choice) => choice.cwd === requestedCwd && choice.node === requestedNode,
    );
    if (values.repoRoot !== null || choices.length === 0 || requestedProject) return;

    const selected = resolveLaunchProject({
      choices,
      requestedCwd,
      requestedNode,
      remembered: restoredProject.current,
    });
    if (selected) set(projectSelectionValues(selected));
  }, [choices, search, set, values.repoRoot]);

  const selected = projects.find((project) => project.cwd === values.selectedProjectCwd);
  const placement = PLACEMENTS[values.branchMode];
  const label = selected ? `${selected.repo_name} · ${placement.label}` : "Project";

  return (
    <LaunchPillMenu
      kind="project"
      ariaLabel="Project"
      label={label}
      leading={<FolderGit2Icon aria-hidden />}
      disabledReason={disabledReason}
      error={placementProblem}
      current={
        <ModelMenuCurrent
          mark={<FolderGit2Icon aria-hidden />}
          name={selected?.repo_name ?? "No project"}
          description={selected ? placement.label : "Choose a project to start"}
        />
      }
    >
    <ModelMenuRule />
    <LaunchPill
      row="Project"
      kind="project"
      ariaLabel="Project"
      // `selectedProjectCwd`, NOT `projectCwd`. The two used to be the same
      // field and are not any more: `projectCwd` is the WORKING DIRECTORY the
      // user picked, which the working-directory pill owns and sets to a
      // labelled path like `homelab/litellm`. Reading it here made this pill
      // show no selection the moment a project was chosen (the seed clears it
      // to null) and then match no project at all once a directory was picked
      // — so the project could not be changed again. This pill's identity is
      // the project's own cwd, which is what `selectedProjectCwd` carries.
      value={values.selectedProjectCwd}
      options={options}
      // The noun is the list's, not the vendored default's: filtering to
      // nothing said "No models found." in the Project picker, and the search
      // box called itself "Search models...".
      searchNoun="projects"
      // The project names itself and nothing else: placement is the
      // Placement pill's, and riding it here made the list a form.
      fallbackLabel="Project"
      onSelect={(cwd) => {
        const selected = choices.find(
          (choice) => choice.cwd === cwd && choice.node === values.node,
        );
        if (!selected) return;
        rememberProject(selected);
        // A directory selected under the previous project could name a different
        // location here, so the new project's own cwd becomes the fresh seed.
        set(projectSelectionValues(selected));
      }}
    >
      {/*
        No explicit close: the pill's open key lives in `LaunchPillGroup`, whose
        setter is not exposed to a child, so the dialog opens over the menu.
        The prompt draft is untouched; only the project selection changes.
      */}
      <Button
        variant="ghost"
        size="sm"
        className="w-full justify-start gap-1.5"
        data-testid="launch-project-add"
        onClick={() =>
          openWizard({
            // A project is added on this daemon, never on another host.
            onAdded: (added) => {
              rememberProject({ ...added, node: null, label: "" });
              set(projectSelectionValues({ ...added, node: null }));
            },
          })
        }
      >
        <FolderPlusIcon className="size-[1em] shrink-0" aria-hidden />
        <span>Add project…</span>
      </Button>
    </LaunchPill>
    <ModelMenuRule />
    <BranchPill row />
    </LaunchPillMenu>
  );
}
