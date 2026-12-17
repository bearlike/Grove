"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { AlertCircleIcon, ReplyIcon, Trash2Icon, XIcon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  REMOTE_FILE_HINT,
  utf8ByteLength,
  type MailRecipient,
  type SendOutcomeMessage,
} from "@/lib/grove/adapters/inbox";
import { FileTray, MailAttachButton } from "./file-tray";
import { MailAvatar } from "./mail-avatar";
import { handleMailPaste, type MailFilesController } from "./use-mail-files";

/**
 * Inline plain-text reply editor mounted after the last letter in a conversation.
 *
 * Users type Markdown in the plain textarea; it renders as Markdown after
 * delivery. Supports Cmd/Ctrl+Enter to send this plain text reply only.
 *
 * Args:
 *   recipient: Fixed workspace recipient of the open conversation.
 *   userLabel: Display name for the signed-in user avatar.
 *   body: Current reply text draft.
 *   bodyLimitBytes: UTF-8 byte ceiling from the mailbox directory.
 *   files: Shared file staging controller for plain replies.
 *   sending: True while upload or delivery is in flight.
 *   outcome: Inline refusal or unknown-delivery message, if any.
 *   onChangeBody: Update reply text draft.
 *   onSend: Trigger upload and send.
 *   onClose: Save draft and close the inline editor.
 *   onDiscard: Clear reply text and staged files and close the editor.
 * Returns:
 *   Inline reply editor markup.
 */
export function ReplyEditor({
  recipient,
  userLabel = "Me",
  body,
  bodyLimitBytes,
  files,
  sending,
  outcome,
  onChangeBody,
  onSend,
  onClose,
  onDiscard,
}: {
  readonly recipient: MailRecipient;
  readonly userLabel?: string;
  readonly body: string;
  readonly bodyLimitBytes: number;
  readonly files: MailFilesController;
  readonly sending: boolean;
  readonly outcome: SendOutcomeMessage | null;
  readonly onChangeBody: (next: string) => void;
  readonly onSend: () => void;
  readonly onClose: () => void;
  readonly onDiscard: () => void;
}): ReactNode {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    textareaRef.current?.focus({ preventScroll: true });
    const raf = window.requestAnimationFrame(() => {
      const reducedMotion =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      containerRef.current?.scrollIntoView?.({
        block: "nearest",
        behavior: reducedMotion ? "auto" : "smooth",
      });
    });
    return () => window.cancelAnimationFrame(raf);
  }, []);

  const bodyBytes = utf8ByteLength(body);
  const overLimit = bodyBytes > bodyLimitBytes;
  const canSend =
    body.trim().length > 0 &&
    !overLimit &&
    !files.hasMissing &&
    !files.uploading &&
    !sending;

  return (
    <div ref={containerRef} className="mail-reply" data-testid="mail-reply-editor">
      <MailAvatar name={userLabel} self size="lg" />

      <div
        role="group"
        aria-label={`Reply to ${recipient.title}`}
        className="mail-card mail-reply-editor surface-raised flex min-w-0 flex-1 flex-col"
      >
        <div className="mail-card-head justify-between text-sm text-content-tertiary">
          <span className="flex min-w-0 items-center gap-2">
            <ReplyIcon aria-hidden className="size-4 shrink-0" />
            <span className="truncate text-content-primary">{recipient.title}</span>
          </span>

          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon-xs"
            tooltip="Save and close reply"
            disabled={sending}
            className="shrink-0"
            onClick={onClose}
          >
            <XIcon className="size-3.5" />
          </TooltipIconButton>
        </div>

        <div className="mail-reply-body flex flex-col">
        <Textarea
          ref={textareaRef}
          value={body}
          disabled={sending}
          rows={4}
          aria-label={`Reply to ${recipient.title}`}
          placeholder="Write a reply"
          onChange={(event) => onChangeBody(event.target.value)}
          onPaste={(event) =>
            handleMailPaste(event, {
              files,
              canAttach: recipient.canReceiveFiles,
              disabled: sending,
              blockedMessage: REMOTE_FILE_HINT,
            })
          }
          onKeyDown={(event) => {
            if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
              event.preventDefault();
              if (canSend) onSend();
            }
          }}
          className="mail-input-bare min-h-38 px-0 text-sm focus-visible:ring-0"
          data-testid="mail-reply-textarea"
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
          onPickReattach={recipient.canReceiveFiles ? () => fileInputRef.current?.click() : undefined}
        />

        {outcome ? (
          <Alert variant={outcome.tone === "error" ? "destructive" : "default"} role="alert">
            <AlertCircleIcon aria-hidden className="size-4" />
            <AlertDescription>{outcome.text}</AlertDescription>
          </Alert>
        ) : null}
        </div>

        <div className="mail-card-foot">
          <span title={canSend || sending ? undefined : "Write a reply first"}>
            <Button
              type="button"
              size="lg"
              disabled={!canSend}
              onClick={onSend}
              className="mail-primary-btn"
              data-testid="mail-reply-send"
            >
              {sending ? "Sending..." : "Send"}
            </Button>
          </span>

          <MailAttachButton
            inputRef={fileInputRef}
            onSelect={files.addFiles}
            disabled={sending || !recipient.canReceiveFiles}
            tooltip={recipient.canReceiveFiles ? "Attach files" : REMOTE_FILE_HINT}
          />

          <div className="flex-1" />

          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon"
            tooltip="Discard reply"
            disabled={sending}
            onClick={onDiscard}
            data-testid="mail-reply-discard"
          >
            <Trash2Icon className="size-4" />
          </TooltipIconButton>
        </div>
      </div>
    </div>
  );
}
