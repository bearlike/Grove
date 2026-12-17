"use client";

import { useEffect, useState, type ReactNode } from "react";
import { DownloadIcon, LinkIcon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { kindLabel } from "@/components/grove/attachment-file";
import { FileTypeIcon } from "@/components/grove/workspace/file-type-icon";
import { mimeFromName } from "@/lib/grove/adapters";
import { GroveClient, type MailboxFile } from "@/lib/grove/api";

const IMAGE = /\.(png|jpe?g|webp|gif|avif)$/i;
const TEXT = /\.(md|markdown|txt|log|csv|json|ya?ml)$/i;

function FileIcon({ file }: { file: MailboxFile }) {
  return file.url ? <LinkIcon aria-hidden className="size-4 shrink-0" /> : <FileTypeIcon path={file.name} />;
}

/** Let the stem shrink first, even in a narrow split pane. */
export function FileLabel({ file }: { file: MailboxFile }) {
  const name = file.name.trim() || file.id;
  const suffix = file.url ? "" : name.match(/\.[\p{L}\d]{1,12}$/u)?.[0] ?? "";
  return (
    <span className="mail-file-label flex min-w-0 items-center gap-2" title={name}>
      <FileIcon file={file} />
      <span className="flex min-w-0">
        <span className="truncate">{name.slice(0, name.length - suffix.length)}</span>
        {suffix && <span className="shrink-0">{suffix}</span>}
      </span>
    </span>
  );
}

/** The image itself, a text file's opening lines, or the type's icon. Never contact an external link until clicked. */
function Thumbnail({ file, url }: { file: MailboxFile; url?: string }) {
  const [failed, setFailed] = useState(false);
  const [text, setText] = useState("");
  const readable = TEXT.test(file.name);
  useEffect(() => {
    if (!url || !readable) return;
    const control = new AbortController();
    fetch(url, { signal: control.signal })
      .then(async (response) => {
        const reader = response.ok ? response.body?.getReader() : undefined;
        if (!reader) return;
        setText(new TextDecoder().decode((await reader.read()).value).slice(0, 600));
        // The first chunk holds the opening lines, so a long log is never downloaded whole.
        if (!(await reader.read()).done) control.abort();
      })
      .catch(() => {});
    return () => control.abort();
  }, [url, readable]);

  return (
    // The well takes its kind's quiet tint, so a row of files tells apart at a glance.
    <span className="mail-thumbnail" aria-hidden
      data-kind={file.url ? "link" : kindLabel(mimeFromName(file.name)).toLowerCase()}>
      {file.url ? <LinkIcon /> : url && !failed && IMAGE.test(file.name) ? (
        <img loading="lazy" alt="" src={url} onError={() => setFailed(true)} />
      ) : text ? <span className="mail-thumbnail-text text-xs">{text}</span> : <FileTypeIcon path={file.name} />}
    </span>
  );
}

/** Gmail's card: a preview over the name. Hover or focus shows the whole name and Download. */
function FileCard({ file, workspaceId, onOpenFile }: {
  file: MailboxFile;
  workspaceId?: string;
  onOpenFile: (file: MailboxFile) => void;
}) {
  const name = file.name.trim() || file.id;
  const link = file.source === "artifact" ? file.url : null;
  const url = !file.url && workspaceId
    ? `${GroveClient.basePath}/workspaces/${encodeURIComponent(workspaceId)}/${file.source === "artifact" ? "artifacts" : "attachments"}/${encodeURIComponent(file.id)}/content`
    : undefined;
  const face = (
    <>
      <Thumbnail file={file} url={url} />
      <FileLabel file={file} />
      <span className="mail-file-hover" aria-hidden>
        <span className="flex min-w-0 items-start gap-2">
          <FileIcon file={file} />
          <span className="line-clamp-3 min-w-0 font-medium text-content-primary">{name}</span>
        </span>
        {link && <span className="truncate text-xs text-content-tertiary">{URL.canParse(link) ? new URL(link).hostname : link}</span>}
      </span>
    </>
  );
  return (
    <div className="mail-card mail-file-card surface-raised">
      {link ? (
        <a href={link} target="_blank" rel="noreferrer" aria-label={`Open ${name} in a new tab`}
          className="mail-file-open text-sm" data-testid="mail-attachment-link">{face}</a>
      ) : (
        <button type="button" onClick={() => onOpenFile(file)} aria-label={`Open ${name}`}
          className="mail-file-open text-sm" data-testid="mail-attachment-button">{face}</button>
      )}
      {url && (
        <TooltipIconButton asChild tooltip={`Download ${name}`} className="mail-file-download"
          data-testid="mail-attachment-download">
          <a href={url} download={name}><DownloadIcon className="size-4" /></a>
        </TooltipIconButton>
      )}
    </div>
  );
}

/** A letter shows its files as cards under a title. Details lists the same files as rows. */
export function AttachmentFooter({
  files, onOpenFile, workspaceId, compact = false,
}: {
  readonly files: readonly MailboxFile[];
  readonly onOpenFile: (file: MailboxFile) => void;
  readonly workspaceId?: string;
  readonly compact?: boolean;
}): ReactNode {
  if (!files.length) return null;
  const heading = files.length === 1 ? "One attachment" : `${files.length} attachments`;
  return (
    <footer className="mail-attachment-footer" aria-label={heading} data-compact={compact}
      data-testid="mail-attachment-footer">
      {!compact && <h3 className="mb-3 text-sm font-medium text-content-primary">{heading}</h3>}
      <div className={compact ? "flex flex-col" : "mail-file-grid"}>
        {files.map((file, index) => {
          const key = `${file.source}:${file.id}:${index}`;
          if (!compact) return <FileCard key={key} file={file} workspaceId={workspaceId} onOpenFile={onOpenFile} />;
          return file.source === "artifact" && file.url ? (
            <a key={key} href={file.url} target="_blank" rel="noreferrer" title={file.url}
              className="mail-file-chip text-sm" data-testid="mail-attachment-link"><FileLabel file={file} /></a>
          ) : (
            <button key={key} type="button" onClick={() => onOpenFile(file)}
              className="mail-file-chip text-sm" data-testid="mail-attachment-button"><FileLabel file={file} /></button>
          );
        })}
      </div>
    </footer>
  );
}
