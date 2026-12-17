"use client";

import { useState, type ReactNode } from "react";
import { XIcon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { AgentMark } from "@/components/grove/agent-mark";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  filterRecipients,
  mailboxAddressKey,
  type MailRecipient,
} from "@/lib/grove/adapters/inbox";
import type { MailboxAddress } from "@/lib/grove/api";
import { MailAvatar } from "./mail-avatar";

/**
 * Searchable workspace recipient selector for the Compose To row.
 *
 * Uses `ui/command` with `shouldFilter={false}` so multi-term search runs
 * against title, project, node, provider, and exact Grove address without
 * cmdk's title-only matcher dropping valid matches. Selection is always keyed
 * by full `MailboxAddress`.
 *
 * Args:
 *   recipients: Resolved live and unavailable workspace contacts.
 *   selectedAddress: Currently selected recipient address, or null.
 *   disabled: Disables changing the recipient while sending is in flight.
 *   onSelect: Called with the chosen `MailboxAddress`.
 *   onClear: Called when the user removes the chosen recipient.
 * Returns:
 *   Selected recipient chip or interactive search combobox.
 */
export function RecipientField({
  recipients,
  selectedAddress,
  disabled = false,
  onSelect,
  onClear,
}: {
  readonly recipients: readonly MailRecipient[];
  readonly selectedAddress: MailboxAddress | null;
  readonly disabled?: boolean;
  readonly onSelect: (address: MailboxAddress) => void;
  readonly onClear: () => void;
}): ReactNode {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);

  const selectedKey = selectedAddress ? mailboxAddressKey(selectedAddress) : null;
  const selected = selectedKey
    ? recipients.find((r) => r.addressKey === selectedKey) ?? null
    : null;

  if (selectedAddress) {
    const title = selected?.title ?? selectedKey ?? selectedAddress.workspace_id;
    const missing = selected === null;
    const offline = selected !== null && !selected.live;

    return (
      <div className="flex min-w-0 flex-1 items-center">
        <div
          className="mail-recipient-chip flex min-w-0 items-center gap-2 px-2"
          data-testid="mail-selected-recipient"
        >
          <MailAvatar name={title} toneKey={selectedKey ?? title} size="sm" />
          <span className="flex min-w-0" title={`Grove ID: ${selectedKey}`}>
            <span className="flex min-w-0 items-baseline gap-2 text-sm font-medium text-content-primary">
              <span className="truncate">{title}</span>
              {selected?.location ? (
                <span className="text-xs font-normal text-content-tertiary">
                  {selected.location}
                </span>
              ) : null}
              {missing ? (
                <span className="text-xs font-normal text-destructive">Unavailable</span>
              ) : offline ? (
                <span className="text-xs font-normal text-content-tertiary">Paused</span>
              ) : null}
            </span>
          </span>

          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon-xs"
            tooltip="Remove recipient"
            disabled={disabled}
            className="shrink-0"
            onClick={() => {
              setQuery("");
              onClear();
            }}
            data-testid="mail-remove-recipient"
          >
            <XIcon className="size-3.5" />
          </TooltipIconButton>
        </div>
      </div>
    );
  }

  const matches = filterRecipients(recipients, query);

  return (
    <div
      className="relative min-w-0 flex-1"
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setOpen(false);
        }
      }}
    >
      <Command shouldFilter={false} className="overflow-visible bg-transparent">
        <CommandInput
          value={query}
          disabled={disabled}
          onValueChange={(next) => {
            setQuery(next);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onKeyDown={(event) => {
            if (event.key === "Escape" && open) {
              event.stopPropagation();
              setOpen(false);
            }
          }}
          placeholder="Session, project, node or address"
          aria-label="To"
          data-testid="mail-compose-to-input"
        />

        {open ? (
          <div className="mail-recipient-popover absolute inset-x-0 top-full z-20 mt-1 overflow-hidden">
            <CommandList className="max-h-60" aria-label="Workspace recipients">
              <CommandEmpty>No matching workspace</CommandEmpty>
              {matches.length > 0 ? (
                <CommandGroup>
                  {matches.map((recipient) => (
                    <CommandItem
                      key={recipient.addressKey}
                      value={recipient.addressKey}
                      disabled={!recipient.live}
                      onSelect={() => {
                        if (!recipient.live) return;
                        setQuery("");
                        setOpen(false);
                        onSelect(recipient.address);
                      }}
                      className="flex items-start gap-2.5 py-2"
                      data-testid="mail-recipient-option"
                    >
                      <MailAvatar
                        name={recipient.title}
                        toneKey={recipient.addressKey}
                        size="sm"
                      />
                      <span className="flex min-w-0 flex-1 flex-col">
                        <span className="flex flex-wrap items-baseline gap-x-2 text-sm font-medium text-content-primary">
                          <span className="truncate">{recipient.title}</span>
                          {recipient.location ? (
                            <span className="text-xs font-normal text-content-tertiary">
                              {recipient.location}
                            </span>
                          ) : null}
                        </span>
                        <span className="truncate font-mono text-xs text-content-tertiary">
                          {recipient.addressKey}
                        </span>
                      </span>
                      <span className="flex shrink-0 items-center gap-1 pt-0.5 text-xs text-content-tertiary">
                        {recipient.live ? (
                          <>
                            {recipient.provider ? (
                              <AgentMark
                                agentName={recipient.provider}
                                className="size-3.5 shrink-0"
                              />
                            ) : null}
                            <span>{recipient.provider || "Live"}</span>
                          </>
                        ) : (
                          <span>Paused</span>
                        )}
                      </span>
                    </CommandItem>
                  ))}
                </CommandGroup>
              ) : null}
            </CommandList>
          </div>
        ) : null}
      </Command>
    </div>
  );
}
