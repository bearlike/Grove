import type { DashboardSnapshotView } from "@/lib/grove/api";

type ProjectGroup = DashboardSnapshotView["projects"][number];

/** One machine in the fleet and the checkouts it holds. */
export interface FleetNode {
  /** The node's name as a request addresses it; `null` is the daemon this app talks to. */
  readonly node: string | null;
  /** The name a reader sees, which for this daemon is the hub's own. */
  readonly name: string;
  readonly projects: readonly ProjectGroup[];
}

/**
 * The hosts a fleet spans, the hub first, each with its projects.
 *
 * Empty outside a federation: `snapshot.node` is the hub naming itself, and a
 * daemon that names no host has one, which is not a choice worth drawing. A
 * host with no project is absent too, since nothing can be created there.
 */
export function fleetNodes(snapshot: DashboardSnapshotView | null | undefined): FleetNode[] {
  const hub = snapshot?.node;
  if (!snapshot || !hub) return [];
  const hosts = new Map<string | null, ProjectGroup[]>();
  for (const project of snapshot.projects) {
    const node = project.node ?? null;
    hosts.set(node, [...(hosts.get(node) ?? []), project]);
  }
  return [...hosts].map(([node, projects]) => ({ node, name: node ?? hub, projects }));
}

/**
 * The name to show for where something runs, or `null` when saying so adds
 * nothing: outside a federation, and on a hub whose nodes list no project,
 * every row runs in the one place there is.
 */
export function nodeLabel(
  snapshot: DashboardSnapshotView | null | undefined,
  node: string | null | undefined,
): string | null {
  const hosts = fleetNodes(snapshot);
  if (hosts.length < 2) return null;
  return hosts.find((host) => host.node === (node ?? null))?.name ?? node ?? null;
}

/**
 * The project to land on when the draft moves to `host`.
 *
 * The same repository where the host holds it, matched by name because a
 * checkout's path differs from machine to machine; otherwise the host's first.
 * `null` only for a host with no project, which {@link fleetNodes} never lists.
 */
export function counterpartProject(host: FleetNode, repoName: string | null): ProjectGroup | null {
  return host.projects.find((project) => project.repo_name === repoName) ?? host.projects[0] ?? null;
}
