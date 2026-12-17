"use client";

import { useState } from "react";
import { ExternalLinkIcon, MoreHorizontalIcon, PencilIcon, PinIcon, PinOffIcon, Trash2Icon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { artifactHref, artifactName } from "@/lib/grove/adapters";
import type { ArtifactRef } from "@/lib/grove/api";
import { useAttachArtifact, useDetachArtifact, useSetArtifactPin } from "@/lib/grove/hooks";

/**
 * One artifact row with its options: open in a new tab, edit the title, pin
 * or unpin, and remove.
 *
 * The same shape as a session row in the rail: a right-click anywhere on the
 * row opens the menu, and a trailing button opens it for touch and keyboard.
 * The button takes no room at rest. It appears over the row's end on hover,
 * on keyboard focus and while its menu is open.
 *
 * Remove is one item whose dialog asks the question that matters: take the
 * artifact off this workspace and keep the file, or delete the file too. A
 * link has no file, so its dialog only confirms.
 *
 * @param children The row itself, a link or a button that opens the artifact.
 * @param detail Where the artifact is, as the row already shows it.
 * @param pinned Whether the artifact is pinned to the top of the list.
 */
export function ArtifactRowMenu({
  workspaceId,
  artifact,
  detail,
  pinned,
  children,
}: {
  workspaceId: string;
  artifact: ArtifactRef;
  detail: string;
  pinned: boolean;
  children: React.ReactNode;
}): React.ReactNode {
  const [menuOpen, setMenuOpen] = useState(false);
  const [dialog, setDialog] = useState<"title" | "remove" | null>(null);
  const detach = useDetachArtifact(workspaceId);
  const pin = useSetArtifactPin(workspaceId);
  const isFile = artifact.kind === "file";
  // The menu closes before a dialog opens, so the two never hold focus at once.
  const openDialog = (which: "title" | "remove"): void => {
    setMenuOpen(false);
    setDialog(which);
  };
  const remove = (deleteFile: boolean): void =>
    detach.mutate({ id: artifact.id, deleteFile }, { onSuccess: () => setDialog(null) });

  return (
    <>
      <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
        <div
          className="artifact-row relative flex min-w-0 items-center"
          onContextMenu={(event) => {
            event.preventDefault();
            setMenuOpen(true);
          }}
        >
          {children}
          {/* Over the row's end, never a column of its own: the row keeps its
              full width for the name and the time, and `globals.css` fades the
              button in on a fill that matches the hovered row. */}
          <span className="artifact-row-actions">
            <DropdownMenuTrigger asChild>
              <TooltipIconButton
                tooltip="Artifact options"
                aria-label={`Options for ${artifactName(artifact)}`}
                className="min-h-[24px] min-w-[24px] shrink-0 text-content-tertiary hover:text-content-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
                data-testid="artifact-row-options"
              >
                <MoreHorizontalIcon />
              </TooltipIconButton>
            </DropdownMenuTrigger>
          </span>
        </div>
        <DropdownMenuContent align="end" data-testid="artifact-row-menu">
          <DropdownMenuItem asChild>
            <a href={artifactHref(workspaceId, artifact)} target="_blank" rel="noopener noreferrer">
              <ExternalLinkIcon aria-hidden />
              Open in new tab
            </a>
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => openDialog("title")}>
            <PencilIcon aria-hidden />
            Edit title…
          </DropdownMenuItem>
          <DropdownMenuItem
            disabled={pin.isPending}
            onSelect={() => pin.mutate({ id: artifact.id, pinned: !pinned })}
            data-testid="artifact-row-pin"
          >
            {pinned ? <PinOffIcon aria-hidden /> : <PinIcon aria-hidden />}
            {pinned ? "Unpin" : "Pin to top"}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            variant="destructive"
            onSelect={() => openDialog("remove")}
            data-testid="artifact-row-remove"
          >
            <Trash2Icon aria-hidden />
            Remove…
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Dialog open={dialog === "title"} onOpenChange={(open) => setDialog(open ? "title" : null)}>
        {dialog === "title" ? (
          <TitleForm workspaceId={workspaceId} artifact={artifact} onDone={() => setDialog(null)} />
        ) : null}
      </Dialog>
      <Dialog open={dialog === "remove"} onOpenChange={(open) => setDialog(open ? "remove" : null)}>
        <DialogContent data-testid="artifact-remove-dialog">
          <DialogHeader>
            <DialogTitle>Remove {artifactName(artifact)}?</DialogTitle>
            <DialogDescription>
              {isFile ? (
                <>
                  Remove the reference to take it off this workspace and keep the file. Delete the
                  file to also erase <span className="font-mono">{detail}</span> from disk, which
                  cannot be undone.
                </>
              ) : (
                "This takes the link off this workspace. The page it points to is not affected."
              )}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>
              Cancel
            </Button>
            {isFile ? (
              <Button
                variant="destructive"
                disabled={detach.isPending}
                onClick={() => remove(true)}
                data-testid="artifact-remove-delete"
              >
                Delete file
              </Button>
            ) : null}
            {/* Last, so the choice that loses nothing is the dialog's main action. */}
            <Button
              disabled={detach.isPending}
              onClick={() => remove(false)}
              data-testid="artifact-remove-reference"
            >
              {isFile ? "Remove reference" : "Remove"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** The title field. Mounted only while its dialog is open, so it always opens on the stored title. */
function TitleForm({
  workspaceId,
  artifact,
  onDone,
}: {
  workspaceId: string;
  artifact: ArtifactRef;
  onDone: () => void;
}): React.ReactNode {
  const [title, setTitle] = useState(artifact.title ?? "");
  const attach = useAttachArtifact(workspaceId);
  const next = title.trim();

  return (
    <DialogContent data-testid="artifact-title-dialog">
      <DialogHeader>
        <DialogTitle>Edit title</DialogTitle>
        <DialogDescription>The name this artifact shows under in the workspace.</DialogDescription>
      </DialogHeader>
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          // Attaching the same target with a new title renames the row in place.
          attach.mutate({ target: artifact.target, title: next }, { onSuccess: onDone });
        }}
      >
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="artifact-title">Title</Label>
          <Input
            id="artifact-title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder={artifactName({ ...artifact, title: null })}
            maxLength={200}
            autoFocus
            data-testid="artifact-title-input"
          />
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onDone}>
            Cancel
          </Button>
          {/* shortcut: a title cannot be cleared back to the file name, the attach contract has no "no title" value; add one if asked. */}
          <Button
            type="submit"
            disabled={attach.isPending || next === "" || next === (artifact.title ?? "")}
            data-testid="artifact-title-save"
          >
            Save
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}
