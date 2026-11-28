"use client";

import { useState } from "react";
import { AlarmClockIcon } from "lucide-react";

import { CardDisclosure, CardScroll, CardShell } from "@/components/grove/card";
import { WatchStateBadge } from "@/components/grove/fleet/badges";
import { WATCH_STATES, watchLabel } from "@/components/grove/fleet/tokens";
import {
  absoluteTime,
  durationUntil,
  RelativeTime,
  useNow,
} from "@/components/grove/relative-time";
import { isAwaited, listedWatches, orderWatches, watchSubject } from "@/lib/grove/adapters";
import type { WatchList, WatchView } from "@/lib/grove/api";
import { SHELF_OPEN, ShelfPill } from "./shelf-pill";

/**
 * The watches this workspace has armed — the callbacks it halted to wait for.
 *
 * Closed, it is a bubble on the status shelf counting the watches the agent
 * is still waiting on; opened, it is a card composed like the Queue card (`CardShell` +
 * `CardDisclosure`). Closed by default: a list that opened on its own would
 * push the composer down while someone is typing. Renders nothing when
 * the workspace has never registered a watch — an empty card would claim
 * there is something here to look at.
 */
export function WatchesPanel({
  watches,
  defaultOpen = false,
  open: openProp,
  onOpenChange,
}: {
  watches: WatchList;
  defaultOpen?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}): React.ReactNode {
  const [ownOpen, setOwnOpen] = useState(defaultOpen);
  // The shelf passes both so only one of its cards is open at a time.
  const open = openProp ?? ownOpen;
  const setOpen = onOpenChange ?? setOwnOpen;
  // Optional in the generated type (the contract's `default_factory`), though
  // the daemon always sends it.
  const rows = orderWatches(listedWatches(watches.watches ?? []));
  if (rows.length === 0) return null;

  if (!open) {
    return (
      <ShelfPill
        icon={<AlarmClockIcon aria-hidden />}
        label="Watches"
        summary={summaryLabel(rows)}
        active={rows.filter(isAwaited).length}
        total={rows.length}
        onOpen={() => setOpen(true)}
        data-testid="watch-pill"
      />
    );
  }

  return (
    <CardShell className={SHELF_OPEN} data-testid="watch-card">
      <CardDisclosure
        open={open}
        onOpenChange={setOpen}
        header
        summary={
          <>
            <AlarmClockIcon
              aria-hidden
              className="size-4 shrink-0 text-content-tertiary"
            />
            <span className="shrink-0 text-sm font-medium">Watches</span>
            <span
              className="ms-auto shrink-0 text-xs text-content-tertiary tabular-nums"
              data-testid="watch-summary"
            >
              {summaryLabel(rows)}
            </span>
          </>
        }
      >
        <CardScroll className="divide-y divide-border" data-testid="watch-list">
          {rows.map((watch) => (
            <WatchRow key={watch.id} watch={watch} />
          ))}
        </CardScroll>
      </CardDisclosure>
    </CardShell>
  );
}

/** "2 running · 1 fired" — table order, states with no rows omitted. */
function summaryLabel(rows: readonly WatchView[]): string {
  return WATCH_STATES.map(
    (state) =>
      [state, rows.filter((row) => row.state === state).length] as const,
  )
    .filter(([, count]) => count > 0)
    .map(([state, count]) => `${count} ${watchLabel(state).toLowerCase()}`)
    .join(" · ");
}

function WatchRow({ watch }: { watch: WatchView }): React.ReactNode {
  const subject = watchSubject(watch.predicate);
  // A settled watch's outcome says what happened; a running one has none yet,
  // so its note is what tells a reader which of several it is.
  const detail = watch.outcome?.summary ?? (watch.note || null);
  return (
    <div
      className="min-w-0 px-3 py-2"
      data-testid="watch-row"
      data-state={watch.state}
    >
      <div className="flex min-w-0 items-center gap-1.5">
        <span className="min-w-0 truncate text-sm font-medium" title={subject}>
          {subject}
        </span>
        <WatchStateBadge state={watch.state} />
      </div>
      {detail && (
        <p className="truncate text-xs text-content-secondary" title={detail}>
          {detail}
        </p>
      )}
      <p className="text-xs text-content-tertiary">
        {watch.state === "pending" ? (
          // A standing ticket watch has no deadline: it lasts as long as the
          // workspace runs, so it says so instead of counting down.
          watch.expires_at ? (
            <GivesUpIn iso={watch.expires_at} />
          ) : (
            "Watching while the workspace runs"
          )
        ) : (
          <>
            {watchLabel(watch.state)} <RelativeTime iso={watch.settled_at} />
          </>
        )}
      </p>
    </div>
  );
}

/**
 * How long until a running watch gives up. The server renders the absolute
 * instant and the countdown replaces it after mount — the same hydration rule
 * `RelativeTime` follows, pointed at a future instant.
 */
function GivesUpIn({ iso }: { iso: string }): React.ReactNode {
  const now = useNow();
  return (
    <time dateTime={iso} title={absoluteTime(iso)}>
      Gives up{" "}
      {now === null
        ? `at ${absoluteTime(iso)}`
        : `in ${durationUntil(iso, now)}`}
    </time>
  );
}
