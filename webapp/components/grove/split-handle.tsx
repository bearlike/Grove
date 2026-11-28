"use client";

import type { ComponentProps, ReactNode } from "react";

import { ResizableHandle } from "@/components/ui/resizable";
import { cn } from "@/lib/utils";

/**
 * The one handle between two panels, everywhere the app splits.
 *
 * It draws no divider: the handle IS the shell's gap, so two panels sit apart
 * on the canvas and the space between them is what you drag. `shell-split` in
 * `globals.css` owns that width, the hairline shown while it is pointed at,
 * dragged or focused, and the collapse to nothing when the handle is disabled.
 *
 * NO `withHandle`. That prop parks a bordered grip block in the gap, for a
 * control that already says what it does by sitting between two panels.
 *
 * `after:w-3` keeps the INVISIBLE hit area at 12px, wider than the gap. The
 * `::after` belongs to the separator for hit-testing, so hover and drag fire
 * from anywhere in that band.
 */
export function SplitHandle({
  className,
  ...props
}: ComponentProps<typeof ResizableHandle>): ReactNode {
  return (
    <ResizableHandle
      className={cn(
        "shell-split h-full after:w-3",
        className,
      )}
      {...props}
    />
  );
}
