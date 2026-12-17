"use client";

import { useState } from "react";
import { ExternalLinkIcon, LinkIcon, PaperclipIcon, PinIcon, PlusIcon, XIcon } from "lucide-react";

import { CardScroll, PanelSection } from "@/components/grove/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { RelativeTime } from "@/components/grove/relative-time";
import { artifactDetail, artifactFaviconUrl, artifactName, artifactsInOrder } from "@/lib/grove/adapters";
import type { ArtifactRef, WorkspaceStateView } from "@/lib/grove/api";
import { useArtifactTimes, useAttachArtifact, useDetachArtifact } from "@/lib/grove/hooks";
import { cn } from "@/lib/utils";
import { ArtifactRowMenu } from "./artifact-row-menu";
import { ArtifactViewer } from "./artifact-viewer";
import { FileTypeIcon } from "./file-type-icon";

/** The record fields an artifact surface reads: the list, and what makes a path relative. */
type ArtifactOwner = Pick<
  WorkspaceStateView,
  "id" | "artifact_refs" | "artifact_pins" | "worktree_path" | "repo_root"
>;

const ROW = "flex min-w-0 flex-1 items-center gap-2 px-3 py-2.5 text-start";
// Same inset, opaque focus mark a ticket row carries; see `TicketRow` for why.
// The Controls tab's own focus contract (`tests/unit/controls-focus.test.ts`).
const CONTROL_FOCUS = "min-h-[24px] border focus-visible:border-ring focus-visible:ring-ring/50";
// The hover fill is the row wrapper's (`.artifact-row`), so it holds while the pointer is on the options button.
const ROW_ACTION = "focus-visible:inset-ring-2 focus-visible:inset-ring-ring focus-visible:outline-none";

/**
 * The files and links this workspace handed back: a plan, a report, a diagram,
 * an external document. Sits directly under Tickets, because a ticket says what
 * the work is about and an artifact is what the work produced.
 *
 * Pinned artifacts come first and carry a pin mark; within each group the most
 * recently attached is on top. An artifact starts unpinned.
 *
 * Mounted only when something is attached. A READ, like the rest of the Info
 * tab: a click opens the artifact. What can be done TO a row (open in a new
 * tab, edit its title, pin it, remove it) sits behind its right-click menu,
 * `ArtifactRowMenu`. Attaching lives on Controls (`ArtifactControlsCard`).
 *
 * Owner-only: a file artifact is a host path, and the public share payload
 * carries no artifacts at all.
 */
export function ArtifactsCard({ state }: { state: ArtifactOwner }) {
  const pins = state.artifact_pins ?? [];
  const refs = artifactsInOrder(state.artifact_refs ?? [], pins);
  const roots = [state.worktree_path, state.repo_root];
  const times = useArtifactTimes(state.id);
  const [open, setOpen] = useState<ArtifactRef | null>(null);

  // Nothing attached draws nothing: Info is the densest surface in the app,
  // and the Controls card is where the feature is found and used.
  if (refs.length === 0) return null;

  return (
    <PanelSection
      icon={<PaperclipIcon />}
      title="Artifacts"
      summary={<span data-testid="artifact-count">{refs.length} attached</span>}
      flush
      data-testid="artifacts-card"
    >
      <CardScroll className="max-h-80">
        <ul className="divide-y divide-border" data-testid="artifact-refs">
          {refs.map((ref) => (
            <li key={ref.id}>
              <ArtifactRowMenu
                workspaceId={state.id}
                artifact={ref}
                detail={artifactDetail(ref, roots)}
                pinned={pins.includes(ref.id)}
              >
              {ref.kind === "link" ? (
                <a
                  href={ref.target}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={ref.target}
                  className={cn(ROW, ROW_ACTION)}
                  data-testid="artifact-row"
                >
                  <ArtifactLabel artifact={ref} roots={roots} modifiedAt={times.get(ref.id)} pinned={pins.includes(ref.id)} />
                  <ExternalLinkIcon aria-hidden className="size-3.5 shrink-0 text-content-tertiary" />
                </a>
              ) : (
                <button
                  type="button"
                  onClick={() => setOpen(ref)}
                  title={artifactDetail(ref, roots)}
                  className={cn(ROW, ROW_ACTION)}
                  data-testid="artifact-row"
                >
                  <ArtifactLabel artifact={ref} roots={roots} modifiedAt={times.get(ref.id)} pinned={pins.includes(ref.id)} />
                </button>
              )}
              </ArtifactRowMenu>
            </li>
          ))}
        </ul>
      </CardScroll>
      <ArtifactViewer
        workspaceId={state.id}
        artifact={open}
        detail={open ? artifactDetail(open, roots) : ""}
        onClose={() => setOpen(null)}
      />
    </PanelSection>
  );
}

/**
 * Attach and remove, on Controls. Remove here takes the artifact off the
 * workspace and keeps the file; deleting the file is the other choice in the
 * row menu's Remove dialog on Info.
 *
 * One field takes either kind: the daemon decides whether the text is a link
 * or a path and refuses what it will not serve, so its message is shown as is.
 */
export function ArtifactControlsCard({ state }: { state: ArtifactOwner }) {
  const pins = state.artifact_pins ?? [];
  const refs = artifactsInOrder(state.artifact_refs ?? [], pins);
  const roots = [state.worktree_path, state.repo_root];
  const times = useArtifactTimes(state.id);
  const attach = useAttachArtifact(state.id);
  const detach = useDetachArtifact(state.id);
  const [target, setTarget] = useState("");
  const [title, setTitle] = useState("");
  const error = attach.error ?? detach.error;

  return (
    <PanelSection
      icon={<PaperclipIcon />}
      title="Artifacts"
      summary={refs.length > 0 ? `${refs.length} attached` : "None"}
      defaultOpen={refs.length > 0}
      description="Attach a file path or a link. It opens from the Info tab, where a right-click on a row has more."
      data-testid="artifact-controls"
    >
      <form
        className="flex min-w-0 flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          const trimmed = target.trim();
          if (trimmed === "") return;
          attach.mutate(
            { target: trimmed, ...(title.trim() ? { title: title.trim() } : {}) },
            {
              onSuccess: () => {
                setTarget("");
                setTitle("");
              },
            },
          );
        }}
      >
        <Input
          value={target}
          onChange={(event) => setTarget(event.target.value)}
          placeholder="docs/plan.md or https://…"
          aria-label="File path or link"
          className="min-w-40 flex-2 font-mono text-xs"
          data-testid="artifact-target"
        />
        <Input
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          placeholder="Title (optional)"
          aria-label="Title"
          className="min-w-32 flex-1 text-xs"
        />
        <Button
          type="submit"
          size="sm"
          variant="outline"
          disabled={attach.isPending || target.trim() === ""}
          className={CONTROL_FOCUS}
          data-testid="artifact-attach"
        >
          <PlusIcon aria-hidden />
          Attach
        </Button>
      </form>
      {error && (
        <p role="status" className="text-xs text-destructive" data-testid="artifact-error">
          {error.message}
        </p>
      )}
      {refs.length > 0 && (
        <ul className="divide-y divide-border">
          {refs.map((ref) => (
            <li key={ref.id} className="flex min-w-0 items-center gap-2 py-2">
              <ArtifactLabel artifact={ref} roots={roots} modifiedAt={times.get(ref.id)} pinned={pins.includes(ref.id)} />
              <Button
                size="xs"
                variant="ghost"
                disabled={detach.isPending}
                onClick={() => detach.mutate({ id: ref.id })}
                className={CONTROL_FOCUS}
                data-testid="artifact-detach"
              >
                <XIcon aria-hidden />
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
    </PanelSection>
  );
}

/**
 * One artifact's mark, name and location, the same on every surface. Under the
 * name, beside the location, a file says when it last changed. A pinned one
 * ends with the pin mark.
 */
function ArtifactLabel({
  artifact,
  roots,
  modifiedAt,
  pinned,
}: {
  artifact: ArtifactRef;
  roots: readonly string[];
  /** When the file last changed. Absent for a link and for a file that cannot be read. */
  modifiedAt?: string;
  pinned: boolean;
}) {
  return (
    <>
      <ArtifactMark artifact={artifact} />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate text-sm text-content-primary">{artifactName(artifact)}</span>
        <span className="flex min-w-0 items-baseline gap-1 text-xs text-content-tertiary">
          {/* The path gives way first: the time is short and is the newer fact. */}
          <span className="min-w-0 truncate">{artifactDetail(artifact, roots)}</span>
          {modifiedAt ? (
            <>
              <span aria-hidden>·</span>
              <span className="shrink-0" data-testid="artifact-modified">
                Modified <RelativeTime iso={modifiedAt} />
              </span>
            </>
          ) : null}
        </span>
      </span>
      {pinned ? (
        <>
          <PinIcon
            aria-hidden
            className="size-3.5 shrink-0 text-content-tertiary"
            data-testid="artifact-pinned"
          />
          <span className="sr-only">Pinned</span>
        </>
      ) : null}
    </>
  );
}

/**
 * A file's type icon, or a link's own favicon.
 *
 * The favicon is a plain image from the linked site, and it can be missing, so
 * a failed load swaps in the generic link mark at the same footprint. The
 * failure is remembered per URL: a re-render must not retry a dead icon.
 */
function ArtifactMark({ artifact }: { artifact: ArtifactRef }) {
  const favicon = artifactFaviconUrl(artifact);
  const [failed, setFailed] = useState<string | null>(null);
  if (artifact.kind === "file") return <FileTypeIcon path={artifact.target} />;
  if (favicon === null || failed === favicon) {
    return <LinkIcon aria-hidden className="size-4 shrink-0 text-content-tertiary" data-testid="artifact-link-icon" />;
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element -- a 16px third-party favicon; the image optimizer would need every linked host allow-listed
    <img
      src={favicon}
      alt=""
      aria-hidden
      loading="lazy"
      referrerPolicy="no-referrer"
      onError={() => setFailed(favicon)}
      className="size-4 shrink-0"
      data-testid="artifact-favicon"
    />
  );
}
