"use client";

import { useRef, type ReactNode } from "react";
import { AlertCircleIcon, PaperclipIcon, UploadIcon, XIcon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { AttachmentFile } from "@/components/grove/attachment-file";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ATTACHMENT_ACCEPT, formatMailFileSize } from "@/lib/grove/adapters";
import { cn } from "@/lib/utils";
import type { MailFilesController, StagedMailFile } from "./use-mail-files";

/**
 * Shared staged-file tray rendered above Send in Compose, Reply, and QuestionGroup.
 *
 * Shows `AttachmentFile` cards for live staged files, and explicit "Reattach or
 * remove" reminders for files restored from tab storage after a reload.
 *
 * Args:
 *   files: Shared file controller from `useMailFiles`.
 *   onPickReattach: Trigger to open the file picker to reattach a missing reminder.
 *   disabled: Disables removal while a send is in flight.
 *   className: Optional layout classes.
 * Returns:
 *   Tray markup, or null when empty with no error.
 */
export function FileTray({
  files,
  onPickReattach,
  disabled = false,
  className,
}: {
  readonly files: MailFilesController;
  readonly onPickReattach?: () => void;
  readonly disabled?: boolean;
  readonly className?: string;
}): ReactNode {
  if (files.items.length === 0 && !files.error) return null;

  return (
    <div
      className={cn("mail-file-tray flex min-w-0 flex-col gap-2", className)}
      aria-label="Files for this message"
      data-testid="mail-file-tray"
    >
      {files.items.length > 0 ? (
        <div className="flex flex-wrap gap-2">
          {files.items.map((item) =>
            item.state === "missing" ? (
              <MissingFileReminder
                key={item.id}
                item={item}
                disabled={disabled}
                onReattach={onPickReattach}
                onRemove={() => files.removeFile(item.id)}
              />
            ) : (
              <AttachmentFile
                key={item.id}
                name={item.name}
                contentType={item.file?.type}
                size={item.size}
                state={
                  item.state === "uploading"
                    ? "uploading"
                    : item.state === "error"
                      ? "error"
                      : "done"
                }
                onRemove={disabled ? undefined : () => files.removeFile(item.id)}
              />
            ),
          )}
        </div>
      ) : null}

      {files.hasMissing ? (
        <Alert variant="default" role="alert">
          <AlertCircleIcon aria-hidden className="size-4" />
          <AlertDescription>
            Reattach or remove the missing files before sending.
          </AlertDescription>
        </Alert>
      ) : null}

      {files.error ? (
        <Alert variant="destructive" role="alert">
          <AlertCircleIcon aria-hidden className="size-4" />
          <AlertDescription>{files.error}</AlertDescription>
        </Alert>
      ) : null}
    </div>
  );
}

function MissingFileReminder({
  item,
  disabled,
  onReattach,
  onRemove,
}: {
  readonly item: StagedMailFile;
  readonly disabled: boolean;
  readonly onReattach?: () => void;
  readonly onRemove: () => void;
}): ReactNode {
  return (
    <div
      className="mail-staged-file flex min-h-9 max-w-full min-w-0 items-center gap-2 px-2.5 py-1.5 text-sm"
      data-missing="true"
      data-testid="mail-missing-file"
    >
      <span className="min-w-0 flex-1 truncate text-content-primary" title={item.name}>
        {item.name}
      </span>
      <span className="shrink-0 text-xs text-content-tertiary tabular-nums">
        {formatMailFileSize(item.size)}
      </span>
      {onReattach ? (
        <Button
          type="button"
          variant="outline"
          size="xs"
          disabled={disabled}
          onClick={onReattach}
        >
          <UploadIcon aria-hidden className="size-3" />
          Reattach
        </Button>
      ) : null}
      <TooltipIconButton
        type="button"
        tooltip={`Remove ${item.name}`}
        disabled={disabled}
        className="min-h-[24px] min-w-[24px] shrink-0"
        onClick={onRemove}
      >
        <XIcon className="size-3.5" />
      </TooltipIconButton>
    </div>
  );
}

/**
 * Paperclip trigger paired with a hidden multi-file input.
 *
 * Args:
 *   onSelect: Handler receiving the chosen FileList.
 *   disabled: True when sending, no recipient is chosen, or recipient is remote.
 *   tooltip: Accessible label and tooltip explaining why it is enabled or disabled.
 *   inputRef: Optional ref so a sibling reminder button can also trigger the picker.
 * Returns:
 *   Hidden file input and icon button.
 */
export function MailAttachButton({
  onSelect,
  disabled = false,
  tooltip = "Attach files",
  inputRef,
}: {
  readonly onSelect: (files: FileList) => void;
  readonly disabled?: boolean;
  readonly tooltip?: string;
  readonly inputRef?: React.RefObject<HTMLInputElement | null>;
}): ReactNode {
  const internalRef = useRef<HTMLInputElement | null>(null);
  const ref = inputRef ?? internalRef;

  return (
    <>
      <input
        ref={ref}
        type="file"
        multiple
        accept={ATTACHMENT_ACCEPT}
        className="sr-only"
        aria-label={tooltip}
        disabled={disabled}
        onChange={(event) => {
          if (event.target.files && event.target.files.length > 0) {
            onSelect(event.target.files);
          }
          event.target.value = "";
        }}
      />
      <TooltipIconButton
        type="button"
        variant="ghost"
        size="icon"
        tooltip={tooltip}
        disabled={disabled}
        className="min-h-[24px] min-w-[24px] [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
        onClick={() => ref.current?.click()}
        data-testid="mail-attach-button"
      >
        <PaperclipIcon className="size-4" />
      </TooltipIconButton>
    </>
  );
}
