/**
 * A checkout's address in a fleet: the host that holds it and its path there.
 *
 * A path alone stopped being an address the day a hub began listing its nodes'
 * projects. `/home/me/app` on the hub and on a node are two checkouts, with
 * their own branches, agents and config, so every repo-scoped call names the
 * host with the path. The type is what makes that hold: a call site that has
 * only a path does not compile.
 *
 * `node` is `null` for the daemon this app talks to, which is every checkout on
 * a daemon outside a federation. The helpers below then produce exactly what a
 * bare path used to, so a plain daemon's requests and cache keys are unchanged.
 */
export interface RepoRef {
  /** The federation node that holds the checkout; `null` is this daemon. */
  readonly node: string | null;
  /** The repository root as that host names it. */
  readonly root: string;
}

/** The address for a path on a host, or `null` while there is no path yet. */
export function repoRef(
  root: string | null | undefined,
  node: string | null | undefined,
): RepoRef | null {
  return root ? { node: node ?? null, root } : null;
}

/**
 * One string for a path on a host: a cache key, a picker id, an equality check.
 *
 * A newline separates the two parts because neither a node name nor a path the
 * daemon lists can hold one, so no two addresses share a key.
 */
export function nodeKey(node: string | null | undefined, path: string): string {
  return node ? `${node}\n${path}` : path;
}

/** {@link nodeKey} for a whole address; empty for `null`, as a disabled query's key. */
export function repoKey(ref: RepoRef | null): string {
  return ref === null ? "" : nodeKey(ref.node, ref.root);
}

/** The query a repo-scoped daemon route takes: `repo`, and `node` when it is elsewhere. */
export function repoQuery(ref: RepoRef, extra: Record<string, string> = {}): URLSearchParams {
  const query = new URLSearchParams({ repo: ref.root, ...extra });
  if (ref.node !== null) query.set("node", ref.node);
  return query;
}

/** `?node=<name>` for a request the named host must answer; empty for this daemon. */
export function nodeSuffix(node: string | null | undefined): string {
  return node ? `?node=${encodeURIComponent(node)}` : "";
}
