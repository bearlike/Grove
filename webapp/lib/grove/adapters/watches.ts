import type { WatchView } from "@/lib/grove/api";

/**
 * What a watch is waiting on, in the words a reader scans a list by.
 *
 * Mirrors the subject line the daemon writes into the callback mail
 * (`WatchScheduler._subject`), shortened for a row: a commit reads as its
 * first seven characters, the way every other surface here prints one.
 */
export function watchSubject(predicate: WatchView["predicate"]): string {
  switch (predicate.kind) {
    case "ci":
      return `CI on ${predicate.owner}/${predicate.repo}@${predicate.head_sha.slice(0, 7)}`;
    case "command":
      return `Command: ${predicate.argv.join(" ")}`;
    case "timer":
      return "Timer";
    case "ticket":
      return `Changes to ${predicate.ticket_kind === "pull_request" ? "PR" : "issue"} #${predicate.ticket_id}`;
    case "trigger":
      return "Session instructions";
    case "reaper":
      return "Host reaping pass";
    case "idle":
      return "Idle suspension";
  }
}

/**
 * Running watches first, then settled ones — each group newest first.
 *
 * A running watch is the only kind a reader can still act on (cancel it, or
 * know the agent is parked on it); a settled one is history. The daemon lists
 * newest registration first, which would bury a long-running watch under a
 * dozen timers that fired minutes ago.
 */
export function orderWatches(watches: readonly WatchView[]): WatchView[] {
  const running = watches.filter((watch) => watch.state === "pending");
  const settled = watches.filter((watch) => watch.state !== "pending");
  return [...running, ...settled];
}

/** Kinds Grove arms for a workspace's whole life; `STANDING_KINDS` in the daemon's `contracts/watches.py`. */
const STANDING_KINDS: ReadonlySet<WatchView["predicate"]["kind"]> = new Set(["ticket", "trigger", "reaper", "idle"]);

/**
 * Whether an agent halted on this watch and is still waiting for it.
 *
 * A standing watch stays `pending` for as long as its workspace exists and
 * nobody waits on it. Counted as running, it lit the shelf pill's live dot on
 * every workspace, idle ones included.
 */
export function isAwaited(watch: WatchView): boolean {
  return watch.state === "pending" && !STANDING_KINDS.has(watch.predicate.kind);
}

/**
 * The watches worth a row on a workspace page.
 *
 * Every workspace carries one `trigger` watch, the schedule Grove's own
 * instructions run on. Nobody registered it and nothing can be done with it,
 * so listing it gave every workspace a watches pill.
 */
export function listedWatches(watches: readonly WatchView[]): WatchView[] {
  return watches.filter((watch) => watch.predicate.kind !== "trigger");
}
