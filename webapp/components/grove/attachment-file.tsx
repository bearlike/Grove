"use client";

import type { ReactNode } from "react";
import {
  FileArchiveIcon,
  FileBracesIcon,
  FileCodeIcon,
  FileIcon,
  FileImageIcon,
  FileMusicIcon,
  FileSpreadsheetIcon,
  FileTextIcon,
  FileVideoCameraIcon,
  PencilLineIcon,
  XIcon,
  type LucideIcon,
} from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { MarkdownBadgeIcon } from "@/components/grove/workspace/file-type-icon";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { File } from "@/components/assistant-ui/file";
import { mimeFromName } from "@/lib/grove/adapters";
import { cn } from "@/lib/utils";

/**
 * ONE file card — staged on either composer, read back off a sent turn.
 *
 * It is the vendored `File` element and not `ComposerAttachmentChip`, the other
 * file vocabulary assistant-ui ships, because `File` is what the transcript
 * renders: a chip on the composer meant one file drew two ways across a send.
 * Colour and radius are the theme's, through `.attachment-card`.
 */
export type AttachmentFileState = "done" | "uploading" | "error";

/**
 * The one word that types a file, deliberately as coarse as `File.Icon`'s own
 * table and derived from the same input — so the word and the glyph cannot
 * answer "what kind of thing is this" differently.
 */
export function kindLabel(mimeType: string): string {
  const type = mimeType.toLowerCase();
  if (type.startsWith("image/")) return "Image";
  if (type === "application/pdf") return "PDF";
  if (type === "application/json") return "JSON";
  if (type.startsWith("text/")) return "Text";
  if (type.startsWith("audio/")) return "Audio";
  if (type.startsWith("video/")) return "Video";
  return "File";
}

type FileGlyphComponent = LucideIcon | typeof MarkdownBadgeIcon;

/** Extensions the MIME kind alone cannot tell apart, each to its glyph (filled badge for Markdown). */
const GLYPH_BY_EXTENSION: Readonly<Record<string, FileGlyphComponent>> = Object.fromEntries(
  (
    [
      [MarkdownBadgeIcon, "md markdown mdx mdown mkd"],
      [FileSpreadsheetIcon, "csv tsv xls xlsx ods numbers"],
      [FileArchiveIcon, "zip tar gz tgz bz2 xz 7z rar"],
      [FileBracesIcon, "json jsonl yaml yml toml xml"],
      [FileCodeIcon, "py ts tsx js jsx mjs go rs java kt c h cpp cs rb php swift sh sql html css diff patch"],
      [FileTextIcon, "txt log pdf doc docx rtf"],
    ] as const
  ).flatMap(([icon, extensions]) => extensions.split(" ").map((extension) => [extension, icon])),
);

/** One glyph per file, in the app's own icon set: the extension first, then the kind. */
function fileGlyph(name: string, mimeType: string): FileGlyphComponent {
  const byExtension = GLYPH_BY_EXTENSION[name.slice(name.lastIndexOf(".") + 1).toLowerCase()];
  if (byExtension) return byExtension;
  if (mimeType.startsWith("image/")) return FileImageIcon;
  if (mimeType.startsWith("audio/")) return FileMusicIcon;
  if (mimeType.startsWith("video/")) return FileVideoCameraIcon;
  if (mimeType.startsWith("text/")) return FileTextIcon;
  return FileIcon;
}

export function AttachmentFile({
  name,
  contentType,
  size,
  state = "done",
  onEdit,
  onRemove,
  onOpen,
}: {
  readonly name: string;
  /** The browser's recorded guess; the filename is the fallback, through the
   * same rule every surface uses, so one file never draws two icons. */
  readonly contentType?: string | undefined;
  /** Decoded bytes, or absent where nothing weighed the file — the card says so
   * in words rather than stating a number nobody measured. */
  readonly size?: number | null | undefined;
  readonly state?: AttachmentFileState;
  /** Takes no argument on purpose: two staged files may share a name, so the
   * caller closes over the identity it actually holds (an index, a runtime
   * scope), never the filename. */
  readonly onRemove?: (() => void) | undefined;
  /** Open this file for annotation. Same zero-argument shape as `onRemove`,
   * for the same reason; the card only draws it for an image that is not
   * mid-upload, because the editor rasterizes pixels and a file whose bytes
   * are already leaving cannot be overwritten in place. */
  readonly onEdit?: (() => void) | undefined;
  /** Open the file in the viewer. Given only where its bytes can be read back
   * (a sent message in a workspace), which makes the whole card the control. */
  readonly onOpen?: (() => void) | undefined;
}): ReactNode {
  const mimeType = contentType || mimeFromName(name);
  const Glyph = fileGlyph(name, mimeType);
  const editable = state === "done" && onEdit !== undefined && mimeType.startsWith("image/");
  return (
    <File.Root
      size="sm"
      data-state={state}
      // Several facts about one object, not a control — and an unnamed group is
      // announced as nothing, so the filename names it.
      role={onOpen ? "button" : "group"}
      aria-label={onOpen ? `Open ${name}` : name}
      tabIndex={onOpen ? 0 : undefined}
      onClick={onOpen}
      onKeyDown={
        onOpen
          ? (event) => {
              if (event.target !== event.currentTarget) return;
              if (event.key !== "Enter" && event.key !== " ") return;
              event.preventDefault();
              onOpen();
            }
          : undefined
      }
      // ONE WIDTH ON EVERY SURFACE: `File.Root` otherwise sizes to its content,
      // so a staged card and a sent one differed by the remove button only one
      // of them has. `max-w-full` is what still lets it shrink in a narrow pane.
      className={cn(
        "attachment-card w-72 min-w-0 max-w-full",
        onOpen && "cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
      )}
    >
      {/* An outline glyph in the tile's own hue: the tint says "image,
          document, data" at a glance, the glyph says which. */}
      <span
        aria-hidden
        className="attachment-tile flex size-9 shrink-0 items-center justify-center"
        data-kind={kindLabel(mimeType).toLowerCase()}
        data-testid="attachment-tile"
      >
        <Glyph className="size-5 shrink-0" strokeWidth={1.5} />
      </span>
      <span className="flex min-w-0 flex-1 flex-col">
        {/* A TOOLTIP, NOT A `title`: the name is the one string that truncates,
            a native tooltip is mouse-only, and the two cannot be stacked
            because they race (`fleet/badges.tsx`). The trigger is the WRAPPER —
            `asChild` merges its own `data-slot` over the child's, so putting it
            on `File.Name` renames that slot out of the contract. */}
        <TooltipProvider delayDuration={0}>
          <Tooltip>
            <TooltipTrigger asChild>
              <span tabIndex={0} className="flex min-w-0">
                <File.Name className="text-base">{name}</File.Name>
              </span>
            </TooltipTrigger>
            <TooltipContent side="top">{name}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
        {/* ALWAYS PRESENT. `File.Size` formats a bare number, so an absent one
            must never reach it or the card reads `NaN MB` — and a card that
            simply dropped its caption changed height between two files and said
            nothing about why. A status JOINS this line rather than replacing
            the size: a failed upload you can still weigh is more informative. */}
        <span
          data-slot="file-metadata"
          className="text-content-tertiary flex min-w-0 flex-wrap items-center gap-x-1 text-sm"
        >
          <span>{kindLabel(mimeType)}</span>
          <span aria-hidden>·</span>
          {size == null ? <span>Size not recorded</span> : <File.Size bytes={size} />}
          {state === "done" ? null : (
            <>
              <span aria-hidden>·</span>
              <span className={state === "error" ? "text-destructive" : undefined}>
                {state === "error" ? "Upload failed" : "Uploading"}
              </span>
            </>
          )}
        </span>
      </span>
      {editable ? (
        <TooltipIconButton
          tooltip={`Annotate ${name}`}
          side="top"
          type="button"
          className="min-h-[24px] min-w-[24px] shrink-0 self-start"
          onClick={onEdit}
        >
          <PencilLineIcon className="size-3.5" />
        </TooltipIconButton>
      ) : null}
      {state === "uploading" || !onRemove ? null : (
        <TooltipIconButton
          tooltip={`Remove ${name}`}
          side="top"
          type="button"
          // The vendored icon button is `size-6` — 19.2px at this root — and a
          // POINTER does not shrink with the type ramp (design-system §1).
          className="min-h-[24px] min-w-[24px] shrink-0 self-start"
          onClick={onRemove}
        >
          <XIcon className="size-3.5" />
        </TooltipIconButton>
      )}
    </File.Root>
  );
}
