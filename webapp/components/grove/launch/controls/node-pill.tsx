"use client";

import { useMemo, type ReactNode } from "react";

import { LaunchPill, type LaunchPillOption } from "../control-pill";
import { useLaunchControls } from "../launch-state";
import { projectChoice, projectSelectionValues } from "./project-pill";
import { useFleetStream } from "@/components/grove/fleet/use-fleet";
import { counterpartProject, fleetNodes } from "@/lib/grove/adapters";
import { nodeKey } from "@/lib/grove/api";

/**
 * Which machine runs the workspace, when the fleet spans more than one.
 *
 * A checkout belongs to one machine, so this leads the project pill and decides
 * what it lists. Choosing a host moves the draft to the same repository there
 * (or that host's first project), and every control after it then reads that
 * host's own agents, models, branches and runtimes: the whole form is asked of
 * the machine the workspace will be created on.
 *
 * Rendered only on a federation hub that lists a project on a second host;
 * everywhere else there is no choice to offer. The hosts come from the fleet
 * the app already holds, so this costs no request.
 */
export function useNodePill(): { label: string; row: ReactNode } | null {
  const { values, set } = useLaunchControls();
  const { snapshot } = useFleetStream();
  const hosts = useMemo(() => fleetNodes(snapshot), [snapshot]);
  const options = useMemo<readonly LaunchPillOption[]>(
    () =>
      hosts.map((host) => ({
        // `nodeKey` with an empty path: a picker id must be a string, and the
        // hub's own `null` needs one that no node name can equal.
        id: nodeKey(host.node, ""),
        label: host.name,
        description: host.projects.length === 1 ? "1 project" : `${host.projects.length} projects`,
      })),
    [hosts],
  );
  if (hosts.length < 2) return null;

  const current = hosts.find((host) => host.node === values.node);
  const repoName =
    current?.projects.find((project) => project.cwd === values.selectedProjectCwd)?.repo_name ?? null;

  const row = (
    <LaunchPill
      row="Node"
      kind="node"
      ariaLabel="Node"
      value={nodeKey(values.node, "")}
      options={options}
      searchNoun="nodes"
      fallbackLabel={current?.name ?? "Node"}
      onSelect={(id) => {
        const host = hosts.find((candidate) => nodeKey(candidate.node, "") === id);
        const project = host ? counterpartProject(host, repoName) : null;
        if (project) set(projectSelectionValues(projectChoice(project)));
      }}
    />
  );
  return { label: current?.name ?? "Node", row };
}
