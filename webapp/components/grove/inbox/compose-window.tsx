"use client";

import { useEffect, useRef, type ReactNode } from "react";
import {
  AlertCircleIcon,
  ArrowUpRightIcon,
  BoldIcon,
  ChevronDownIcon,
  ChevronUpIcon,
  LinkIcon,
  Maximize2Icon,
  Minimize2Icon,
  MinusIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { ShellHeader } from "@/components/grove/shell/shell-header";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  mailboxAddressKey,
  MAX_MAIL_SUBJECT,
  REMOTE_FILE_HINT,
  utf8ByteLength,
  type MailRecipient,
  type SendOutcomeMessage,
} from "@/lib/grove/adapters/inbox";
import type { MailboxAddress } from "@/lib/grove/api";
import type { ComposeMailDraft } from "@/lib/grove/runtime/mail-draft";
import { FileTray, MailAttachButton } from "./file-tray";
import { RecipientField } from "./recipient-field";
import { handleMailPaste, type MailFilesController } from "./use-mail-files";

/** Display mode of the in-flow Compose panel. */
export type ComposeWindowMode = "closed" | "open" | "minimized" | "expanded";

/**
 * The one floating window in Inbox, for new mail only. Replies open inline.
 *
 * It docks to the bottom right of the mail surface and the reader keeps room
 * under its last letter, so nothing stays hidden behind it. Minimised it is a
 * tab on the bottom edge. Popped out it is the vendored dialog. On a narrow
 * page it takes the page.
 *
 * Args:
 *   mode: Current window state (`closed`, `open`, `minimized`, `expanded`).
 *   solo: Compose owns the shell header when it replaces the mail panels.
 *   draft: Current compose draft fields (recipient, subject, body).
 *   recipients: Resolved directory contacts for the To combobox.
 *   bodyLimitBytes: UTF-8 byte ceiling from the directory.
 *   files: Shared file staging controller for Compose.
 *   sending: True while uploads or compose delivery are in flight.
 *   outcome: Inline refusal, unknown-delivery, or recipient-change notice.
 *   onModeChange: Change window mode (minimize, expand, restore, close).
 *   onSelectRecipient: Choose a destination workspace.
 *   onClearRecipient: Remove the destination workspace (clearing staged files).
 *   onChangeSubject: Update subject text.
 *   onChangeBody: Update body text.
 *   onSend: Trigger upload and compose delivery; `openSession=true` opens the workspace after send.
 *   onDiscard: Discard draft and close Compose.
 * Returns:
 *   In-flow Compose panel, minimized dock button, or null when closed.
 */
export function ComposeWindow({
  mode,
  solo,
  draft,
  recipients,
  bodyLimitBytes,
  files,
  sending,
  outcome,
  onModeChange,
  onSelectRecipient,
  onClearRecipient,
  onChangeSubject,
  onChangeBody,
  onSend,
  onDiscard,
}: {
  readonly mode: ComposeWindowMode;
  readonly solo: boolean;
  readonly draft: ComposeMailDraft;
  readonly recipients: readonly MailRecipient[];
  readonly bodyLimitBytes: number;
  readonly files: MailFilesController;
  readonly sending: boolean;
  readonly outcome: SendOutcomeMessage | null;
  readonly onModeChange: (next: ComposeWindowMode) => void;
  readonly onSelectRecipient: (address: MailboxAddress) => void;
  readonly onClearRecipient: () => void;
  readonly onChangeSubject: (next: string) => void;
  readonly onChangeBody: (next: string) => void;
  readonly onSend: (openSession?: boolean) => void;
  readonly onDiscard: () => void;
}): ReactNode {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const bodyRef = useRef<HTMLTextAreaElement | null>(null);
  /** Wrap the selection in Markdown. The letter renders it once sent. */
  const wrap = (before: string, after: string): void => {
    const field = bodyRef.current;
    if (!field) return;
    const { selectionStart: from, selectionEnd: to, value } = field;
    onChangeBody(value.slice(0, from) + before + value.slice(from, to) + after + value.slice(to));
    requestAnimationFrame(() => {
      field.focus();
      field.setSelectionRange(from + before.length, to + before.length);
    });
  };
  const selectedKey = draft.recipient ? mailboxAddressKey(draft.recipient) : null;
  const prevSelectedKeyRef = useRef<string | null>(selectedKey);
  const clearFilesError = files.clearError;

  // Clear stale paste/file errors when the user picks, switches, or clears the recipient.
  useEffect(() => {
    if (prevSelectedKeyRef.current !== selectedKey) {
      prevSelectedKeyRef.current = selectedKey;
      clearFilesError();
    }
  }, [selectedKey, clearFilesError]);

  if (mode === "closed") return null;

  const title = draft.subject.trim() || "New message";

  if (mode === "minimized") {
    return (
      <button
        type="button"
        onClick={() => onModeChange("open")}
        className="mail-compose-dock light-sheet flex items-center justify-between gap-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        aria-label={`Restore draft: ${title}`}
        data-testid="mail-compose-dock"
      >
        <span className="min-w-0 truncate">{title}</span>
        <ChevronUpIcon aria-hidden className="size-4 shrink-0" />
      </button>
    );
  }

  const selectedRecipient = selectedKey
    ? recipients.find((r) => r.addressKey === selectedKey) ?? null
    : null;
  const recipientLive = selectedRecipient?.live ?? false;
  const canAttach = selectedRecipient !== null && selectedRecipient.canReceiveFiles;
  const attachTooltip = !draft.recipient
    ? "Choose a workspace before attaching files"
    : selectedRecipient === null
      ? "This workspace is unavailable and cannot receive files."
      : !selectedRecipient.canReceiveFiles
        ? REMOTE_FILE_HINT
        : "Attach files";

  const bodyBytes = utf8ByteLength(draft.body);
  const overLimit = bodyBytes > bodyLimitBytes;
  const subjectTooLong = draft.subject.length > MAX_MAIL_SUBJECT;
  const canSend =
    draft.recipient !== null &&
    recipientLive &&
    draft.subject.trim().length > 0 &&
    !subjectTooLong &&
    draft.body.trim().length > 0 &&
    !overLimit &&
    !files.hasMissing &&
    !files.uploading &&
    !sending;

  const actions = (
    <div className="flex shrink-0 items-center gap-1">
      <TooltipIconButton tooltip="Minimize" onClick={() => onModeChange("minimized")}>
        <MinusIcon className="size-4" />
      </TooltipIconButton>
      {!solo && (
        <TooltipIconButton
          tooltip={mode === "expanded" ? "Dock" : "Pop out"}
          onClick={() => onModeChange(mode === "expanded" ? "open" : "expanded")}
        >
          {mode === "expanded" ? <Minimize2Icon className="size-4" /> : <Maximize2Icon className="size-4" />}
        </TooltipIconButton>
      )}
      <TooltipIconButton
        tooltip="Save and close"
        onClick={() => onModeChange("closed")}
        data-testid="mail-compose-close"
      >
        <XIcon className="size-4" />
      </TooltipIconButton>
    </div>
  );

  const expanded = mode === "expanded" && !solo;
  const compose = (
    <section
      role={expanded ? undefined : "dialog"}
      aria-label="New message"
      // A composer is a light sheet in both themes, like the thread. As a page it leaves the shell's header to the app theme.
      className={`mail-compose flex min-h-0 min-w-0 flex-col ${solo ? "shell-panel" : "light-sheet"}`}
      data-testid="mail-compose-window"
    >
      {/* On a narrow page Compose is the page, so it carries the shell's header. */}
      {solo ? <ShellHeader title={title} actions={actions} /> : (
        <div className="mail-card-head mail-compose-header">
          <span className="min-w-0 flex-1 truncate text-sm font-medium">{title}</span>
          {actions}
        </div>
      )}

      <div className={solo ? "light-sheet flex min-h-0 flex-1 flex-col" : "contents"}>
      {/* Scrollable form area so To, Subject, body, and files stay reachable at tiny heights */}
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain">
        {/* To row */}
        <div className="mail-compose-field text-sm">
          <span>To</span>
          <RecipientField
            recipients={recipients}
            selectedAddress={draft.recipient}
            disabled={sending}
            onSelect={onSelectRecipient}
            onClear={onClearRecipient}
          />
        </div>

        {/* Subject row */}
        <label className="mail-compose-field text-sm">
          <span>Subject</span>
          <Input
            value={draft.subject}
            disabled={sending}
            maxLength={MAX_MAIL_SUBJECT}
            onChange={(event) => onChangeSubject(event.target.value)}
            className="mail-input-bare px-0 text-sm focus-visible:ring-0"
            data-testid="mail-compose-subject"
          />
        </label>

        {/* Body textarea, files, and notices */}
        <div className="mail-compose-body flex flex-1 flex-col">
          <Textarea
            ref={bodyRef}
            value={draft.body}
            disabled={sending}
            placeholder="Write a message"
            aria-label="Message"
            onChange={(event) => onChangeBody(event.target.value)}
            onPaste={(event) =>
              handleMailPaste(event, {
                files,
                canAttach,
                disabled: sending,
                blockedMessage: attachTooltip,
              })
            }
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault();
                if (canSend) onSend();
              }
            }}
            className="mail-input-bare min-h-24 flex-1 resize-none px-0 text-sm focus-visible:ring-0"
            data-testid="mail-compose-body"
          />

          {overLimit ? (
            <Alert variant="destructive" role="alert">
              <AlertCircleIcon aria-hidden className="size-4" />
              <AlertDescription>
                Message exceeds {bodyLimitBytes.toLocaleString()} bytes. Shorten it and try again.
              </AlertDescription>
            </Alert>
          ) : null}

          <FileTray
            files={files}
            disabled={sending}
            onPickReattach={canAttach ? () => fileInputRef.current?.click() : undefined}
          />

          {outcome ? (
            <Alert
              variant={outcome.tone === "error" ? "destructive" : "default"}
              role="alert"
            >
              <AlertCircleIcon aria-hidden className="size-4" />
              <AlertDescription>{outcome.text}</AlertDescription>
            </Alert>
          ) : null}
        </div>
      </div>

      {/* Footer actions */}
      <div className="mail-card-foot mail-compose-footer">
        <div
          className="mail-split-send inline-flex items-stretch"
          title={canSend || sending ? undefined : "Add a recipient, a subject and a message first"}
          data-testid="mail-compose-send-group"
        >
          <Button
            type="button"
            size="lg"
            disabled={!canSend}
            onClick={() => onSend()}
            className="mail-primary-btn"
            data-testid="mail-compose-send"
          >
            {sending ? "Sending..." : "Send"}
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                size="lg"
                disabled={!canSend}
                aria-label="More send options"
                className="mail-primary-btn px-2"
                data-testid="mail-compose-send-menu"
              >
                <ChevronDownIcon aria-hidden className="size-3.5" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" side="top" className="w-56">
              <DropdownMenuItem
                disabled={!canSend}
                onSelect={() => onSend(true)}
                data-testid="mail-compose-send-open"
              >
                <ArrowUpRightIcon aria-hidden className="size-4" />
                <span>Send and open session</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>

        <MailAttachButton
          inputRef={fileInputRef}
          onSelect={files.addFiles}
          disabled={sending || !canAttach}
          tooltip={attachTooltip}
        />
        <TooltipIconButton tooltip="Bold" disabled={sending} onClick={() => wrap("**", "**")}>
          <BoldIcon className="size-4" />
        </TooltipIconButton>
        <TooltipIconButton tooltip="Link" disabled={sending} onClick={() => wrap("[", "](https://)")}>
          <LinkIcon className="size-4" />
        </TooltipIconButton>

        <div className="flex-1" />

        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip="Discard draft"
          disabled={sending}
          onClick={onDiscard}
          data-testid="mail-compose-discard"
        >
          <Trash2Icon className="size-4" />
        </TooltipIconButton>
      </div>
      </div>
    </section>
  );

  // Popped out, the same window sits in the vendored dialog over a dimmed page.
  return expanded ? (
    <Dialog open onOpenChange={(open) => !open && onModeChange("open")}>
      <DialogContent
        className="mail-compose-dialog"
        showCloseButton={false}
        aria-describedby={undefined}
        // Start in the message, not on a title bar button with its tooltip open.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          bodyRef.current?.focus();
        }}
      >
        <DialogTitle className="sr-only">New message</DialogTitle>
        {compose}
      </DialogContent>
    </Dialog>
  ) : compose;
}
