"use client";

import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/** The row the collapsed status pills share, directly above the composer. An open card takes the full row above them. */
export const SHELF = "flex flex-wrap items-center gap-1.5 empty:hidden";
/** An opened shelf card: full width, above whichever pills stay closed. */
export const SHELF_OPEN = "order-first basis-full";

/**
 * A status card folded down to a bubble: its mark and one number.
 *
 * The number is what is LIVE (running watches, running subagents) with a
 * pulsing dot beside it; with nothing live it falls back to the quiet total, so
 * settled history stays one click away without claiming attention.
 */
export function ShelfPill({
  icon,
  label,
  summary,
  active,
  total,
  value,
  onOpen,
  ...props
}: {
  readonly icon: ReactNode;
  readonly label: string;
  /** The whole account ("2 running · 1 fired"), for hover and screen readers. */
  readonly summary: string;
  readonly active: number;
  readonly total: number;
  /** Printed instead of the number when a count alone is not the signal ("3/6"). */
  readonly value?: string;
  onOpen(): void;
  readonly "data-testid"?: string;
  readonly "data-progress"?: string;
}): ReactNode {
  const live = active > 0;
  return (
    <button
      type="button"
      aria-expanded={false}
      aria-label={`${label}: ${summary}`}
      title={`${label}: ${summary}`}
      onClick={onOpen}
      data-live={live}
      className={cn(
        "inline-flex h-6 shrink-0 items-center gap-1 rounded-full border border-border px-2 text-xs tabular-nums transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring [&_svg]:size-3.5 [@media(pointer:coarse)]:h-9 [@media(pointer:coarse)]:px-3",
        live ? "bg-muted/60 text-content-primary" : "text-content-tertiary",
      )}
      {...props}
    >
      {icon}
      {live ? <span aria-hidden className="bg-primary size-1.5 animate-pulse rounded-full motion-reduce:animate-none" /> : null}
      <span>{value ?? (live ? active : total)}</span>
    </button>
  );
}
