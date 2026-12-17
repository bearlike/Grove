"use client";

import { PanelRightIcon } from "lucide-react";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";

const target = "header-toggle pane-toggle-box shrink-0";

/** Reserve the fixed toggle's exact footprint in the band underneath it. */
export function PaneToggleSlot() {
  return <span aria-hidden className={target} />;
}

/** The right corner mirrors RailToggle. Only inset when the surface wraps its own panels. */
export function ShellPaneToggle({ pressed, inset, label, tooltip = label, onClick, testId = "pane-toggle" }: {
  pressed: boolean;
  inset: boolean;
  label: string;
  tooltip?: string;
  onClick: () => void;
  testId?: string;
}) {
  return (
    <div className="workspace-header shell-pane-toggle pointer-events-none absolute z-10 flex items-center border-b border-transparent pr-4"
      data-split={inset}>
      <TooltipIconButton tooltip={tooltip} aria-pressed={pressed} aria-label={label}
        onClick={onClick} className={`${target} pointer-events-auto`} data-testid={testId}>
        <PanelRightIcon className="header-panel-icon size-4" />
      </TooltipIconButton>
    </div>
  );
}
