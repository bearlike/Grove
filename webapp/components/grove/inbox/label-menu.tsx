"use client";

import { useState, type ReactNode } from "react";
import { FlagIcon, PlusIcon, TagIcon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { PRIORITY_HIGH_LABEL, senderToneIndex } from "@/lib/grove/adapters/inbox";

/** A label keeps one colour everywhere it shows, picked from its name. */
export function MailLabel({ label }: { label: string }) {
  return (
    <span className="mail-tag min-w-0 shrink-0 text-xs" data-label-tone={senderToneIndex(label)} title={label}>
      <span className="truncate">{label}</span>
    </span>
  );
}

/**
 * Dropdown menu to toggle topic labels and high priority on one or more conversations.
 *
 * Args:
 *   availableLabels: Known topic labels across loaded conversations.
 *   activeLabels: Set of labels currently present on every target conversation.
 *   highPriority: True when every target conversation carries `priority:high`.
 *   onToggleLabel: Called with a label name and desired checked state.
 *   onToggleHighPriority: Called with the desired high-priority state.
 *   open: Optional controlled open state (for keyboard shortcut `L`).
 *   onOpenChange: Optional controlled open handler.
 *   disabled: Disables the trigger button.
 * Returns:
 *   Rendered label picker dropdown.
 */
export function LabelMenu({
  availableLabels,
  activeLabels,
  highPriority,
  onToggleLabel,
  onToggleHighPriority,
  open,
  onOpenChange,
  disabled = false,
}: {
  readonly availableLabels: readonly string[];
  readonly activeLabels: ReadonlySet<string>;
  readonly highPriority: boolean;
  readonly onToggleLabel: (label: string, checked: boolean) => void;
  readonly onToggleHighPriority: (checked: boolean) => void;
  readonly open?: boolean;
  readonly onOpenChange?: (open: boolean) => void;
  readonly disabled?: boolean;
}): ReactNode {
  const [draftLabel, setDraftLabel] = useState("");

  const addCustomLabel = (): void => {
    const cleaned = draftLabel
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9:_-]+/g, "-");
    if (!cleaned || cleaned === PRIORITY_HIGH_LABEL) return;
    onToggleLabel(cleaned, true);
    setDraftLabel("");
  };

  return (
    <DropdownMenu open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip="Labels"
          disabled={disabled}
          className="min-h-[24px] min-w-[24px] [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
          data-testid="mail-label-trigger"
        >
          <TagIcon className="size-4" />
        </TooltipIconButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        <DropdownMenuLabel>Label as</DropdownMenuLabel>
        {availableLabels.length === 0 ? (
          <p className="px-2.5 py-1.5 text-xs text-content-tertiary">No labels yet</p>
        ) : (
          availableLabels.map((label) => {
            const checked = activeLabels.has(label);
            return (
              <DropdownMenuCheckboxItem
                key={label}
                checked={checked}
                onSelect={(event) => event.preventDefault()}
                onCheckedChange={(next) => onToggleLabel(label, next === true)}
              >
                <TagIcon aria-hidden className="size-3.5" data-label-tone={senderToneIndex(label)} />
                <span className="truncate">{label}</span>
              </DropdownMenuCheckboxItem>
            );
          })
        )}
        <DropdownMenuSeparator />
        <DropdownMenuCheckboxItem
          checked={highPriority}
          onSelect={(event) => event.preventDefault()}
          onCheckedChange={(next) => onToggleHighPriority(next === true)}
        >
          <FlagIcon aria-hidden className="size-3.5 text-content-tertiary" />
          <span>High priority</span>
        </DropdownMenuCheckboxItem>
        <DropdownMenuSeparator />
        <form
          className="flex items-center gap-1 px-1.5 py-1"
          onSubmit={(event) => {
            event.preventDefault();
            addCustomLabel();
          }}
        >
          <Input
            value={draftLabel}
            onChange={(event) => setDraftLabel(event.target.value)}
            onKeyDown={(event) => event.stopPropagation()}
            placeholder="New label"
            aria-label="New label"
            className="h-7 text-xs"
          />
          <Button
            type="submit"
            variant="ghost"
            size="icon-xs"
            disabled={!draftLabel.trim()}
            aria-label="Add label"
          >
            <PlusIcon className="size-3.5" />
          </Button>
        </form>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
