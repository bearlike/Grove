"use client";

import type { ReactNode } from "react";

import { cn } from "@/lib/utils";
import { LAUNCH_PRESETS } from "./launch-presets";
import { LAUNCH_TESTIDS } from "./launch-state";

/** Compact example chips under the composer: clicking one fills the brief without submitting. */
export function LaunchSuggestions({
  onTry,
}: {
  readonly onTry: (prompt: string) => void;
}): ReactNode {
  return (
    <div
      className="launch-suggestions flex flex-wrap items-center justify-center gap-2"
      aria-label="Example prompts"
      data-testid={LAUNCH_TESTIDS.suggestions}
    >
      {LAUNCH_PRESETS.map(({ id, icon: Icon, tone, title, description, prompt }) => (
        <button
          key={id}
          type="button"
          title={description}
          onClick={() => onTry(prompt)}
          className="launch-suggestion inline-flex min-h-8 items-center gap-2 rounded-lg border border-border/60 bg-muted/40 px-3 py-1 text-sm text-content-secondary transition-colors hover:bg-muted hover:text-content-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring [@media(pointer:coarse)]:min-h-11"
          data-testid={`launch-suggestion-${id}`}
        >
          <Icon
            className={cn("size-4 shrink-0", tone)}
            aria-hidden
            data-slot="launch-suggestion-mark"
          />
          <span className="truncate" data-slot="launch-suggestion-title">
            {title}
          </span>
        </button>
      ))}
    </div>
  );
}
