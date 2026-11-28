"use client";

import type { ReactNode } from "react";
import { CheckIcon } from "lucide-react";

/**
 * The combined model control's root menu, shared by the workspace and launch
 * composers: the selected model on top, then one row per flyout (Effort, More
 * models). Each row is a vendored `ModelSelector.Trigger` wearing these classes,
 * so its flyout keeps the vendored search, list and keyboard handling.
 */

/** A flyout row: full width, label left, value right, the vendored chevron turned to point at the flyout. */
export const MODEL_MENU_ROW =
  "h-auto w-full justify-start gap-2 rounded-lg px-3 py-2 text-sm font-normal [&>svg:last-child]:-rotate-90";

/** The rule between two rows, inset like the rows' text. */
export function ModelMenuRule(): ReactNode {
  return <div aria-hidden className="mx-3 border-t" />;
}

/** The selected model: its mark, name and one line about it, checked. */
export function ModelMenuCurrent({
  mark,
  name,
  description,
}: {
  readonly mark?: ReactNode;
  readonly name: string;
  readonly description?: string | null;
}): ReactNode {
  return (
    <div
      className="flex items-start gap-2 px-3 py-2 text-sm [&_svg:not([class*='size-'])]:size-3.5"
      data-testid="model-menu-current"
    >
      {mark ? <span className="mt-[3px] flex shrink-0 items-center">{mark}</span> : null}
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate font-medium">{name}</span>
        {description ? <span className="text-muted-foreground truncate text-xs">{description}</span> : null}
      </span>
      <CheckIcon aria-hidden className="text-primary mt-0.5 size-4 shrink-0" />
    </div>
  );
}

/** A flyout row's two halves; the trigger appends the chevron. */
export function ModelMenuRowText({
  label,
  value,
  mark,
}: {
  readonly label: string;
  readonly value?: string;
  readonly mark?: ReactNode;
}): ReactNode {
  return (
    <>
      <span className="truncate">{label}</span>
      {value ? (
        <span className="text-muted-foreground ml-auto flex min-w-0 items-center gap-1.5">
          {mark}
          <span className="truncate">{value}</span>
        </span>
      ) : (
        <span className="ml-auto" />
      )}
    </>
  );
}
