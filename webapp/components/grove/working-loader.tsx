"use client";

import { useEffect, useState } from "react";

import { ShimmerLabel } from "@/components/elements/surfaces";
import { liveLabel, liveStepName, operationLabel } from "@/lib/grove/adapters";
import type { NativeOperationView } from "@/lib/grove/api";
import { useLivePulse } from "@/lib/grove/hooks/live-pulse";
import { cn } from "@/lib/utils";

/** A 4x4 grid. `globals.css` scores each cell by its position, so the order is the contract. */
const CELLS = Array.from({ length: 16 }, (_, index) => index);

/**
 * Put a matrix on the document's clock, so every mark on the page shows the
 * same frame.
 *
 * A CSS animation starts when its element mounts, so ten working rows that
 * mounted at ten moments would each be at a different point. Starting them all
 * at time zero lines them up exactly. Nothing ticks afterwards.
 *
 * It runs on mount AND on `animationstart`. The browser creates a new
 * animation whenever a row is revealed or moved, and that one starts on its
 * own clock: on the live rail three marks ran 456ms behind the rest with the
 * mount write alone (2026-12-04).
 */
function inPhase(matrix: HTMLElement | null): void {
  for (const animation of matrix?.getAnimations({ subtree: true }) ?? []) {
    if (animation.startTime !== 0) animation.startTime = 0;
  }
}

/**
 * The mark itself: a 4x4 grid a bright front widens across, centre to corners, with
 * small scored differences in how each cell takes it.
 *
 * It animates on CSS alone (`.working-matrix` in `globals.css`, which holds
 * the whole score): opacity only, which runs on the compositor, so a busy main
 * thread cannot freeze it, a hidden tab runs nothing, and React never
 * re-renders it. The cells never scale or move, which is what keeps the grid
 * even. It replaced a 3x3 grid driven by a shared `setInterval` that
 * re-rendered every cell of every mark four times a second.
 */
function WorkingMatrix(): React.ReactNode {
  return (
    <div
      aria-hidden
      className="working-matrix"
      ref={inPhase}
      onAnimationStart={(event) => inPhase(event.currentTarget)}
    >
      {CELLS.map((cell) => (
        <span key={cell} />
      ))}
    </div>
  );
}

/**
 * The agent is working — shown in the transcript while nothing else says so.
 *
 * Mounting is the gate that matters most: this renders only while the agent
 * actually works, so an idle fleet draws no mark at all.
 *
 * The matrix's SIZE is governed in `globals.css`, not here: the cells are sized
 * off the same ramp step the label reads, so the two stay proportional on every
 * surface.
 */
export function WorkingLoader({
  operation = null,
  liveWorkspaceId = null,
}: {
  operation?: NativeOperationView | null;
  /**
   * A native workspace's id, to follow its live step (thinking, writing, a
   * tool, a sub-agent). Omit for a terminal workspace: it has no owned stream,
   * so there is nothing to watch and no connection worth opening.
   */
  liveWorkspaceId?: string | null;
}) {
  const pulse = useLivePulse(liveWorkspaceId);
  const step = operation === null && pulse?.step ? pulse : null;
  const now = useSecondClock(operation !== null || step !== null);
  // A harness step outranks the live one: a compaction or a retry wait is what
  // the session is doing even while the stream still names its last tool.
  const label =
    now === null
      ? "Working"
      : operation
        ? operationLabel(operation, now)
        : (step && liveLabel(step, now)) ?? "Working";
  const name = operation ? OPERATION_NAME[operation.kind] : step ? liveStepName(step) : null;
  return (
    <div
      data-slot="working-loader"
      // Left, with the footer's siblings: it sits in a column with the sending
      // echo, the plan and the queue, and a centred item in that stack reads
      // as unrelated to the ones above it.
      className="flex flex-col items-start gap-1.5"
      // The same courtesy-confirmation contract `SendingEcho` uses: worth
      // announcing once, never worth interrupting what a reader is already
      // hearing. A step's label ticks every second, and a polite live region
      // re-announces every change to its text — so while a step stands the
      // region is switched off and NAMED instead: a screen reader gets
      // "Compacting context" as the status, not a number per second.
      role="status"
      aria-live={name ? "off" : undefined}
      aria-label={name ?? undefined}
      data-operation={operation?.kind}
      data-step={step?.step ?? undefined}
      data-testid="working-loader"
    >
      <WorkingMatrix />
      {/* The native step when the harness announced one ("Compacting context ·
          41s", "Retrying 2/10 in 8s"), else the plain word. `now` is null until
          mount, so the server and the first client render agree on the word. */}
      <ShimmerLabel className="relative inline-block text-sm text-content-tertiary">{label}</ShimmerLabel>
    </div>
  );
}

const OPERATION_NAME: Record<NativeOperationView["kind"], string> = {
  compacting: "Compacting context",
  retrying: "Retrying a failed request",
};

/**
 * Wall-clock ms, ticking once a second while `live` — and not at all otherwise.
 *
 * Not `useNow`: that clock ticks once a MINUTE because it serves ages, and a
 * compaction lasts tens of seconds, so its elapsed time on a minute clock would
 * read "0s" and then jump. This one exists only while a step is on screen.
 */
function useSecondClock(live: boolean): number | null {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    if (!live) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [live]);
  return now;
}

/**
 * The same mark, without its word, for a row in the rail.
 *
 * A SEPARATE COMPOSITION RATHER THAN A `labelled` PROP — the design system's §3
 * rule, the one `relative-time.tsx` follows with four functions instead of a
 * `precision` knob. The two differ in what they ARE, not in a setting: one is a
 * line in a stack that has room to say "Working", the other is a mark in a
 * 28px title band whose every other pixel is the workspace's name.
 *
 * It draws no label element at all. The name is not lost: it is the wrapper's
 * `aria-label`, so a screen reader still hears "Working" and the title band
 * keeps its pixels.
 */
export function WorkingMark({ className }: { className?: string }) {
  return (
    <div
      data-slot="working-loader"
      className={cn("flex flex-col items-center", className)}
      role="status"
      aria-label="Working"
      data-testid="working-mark"
    >
      <WorkingMatrix />
    </div>
  );
}
