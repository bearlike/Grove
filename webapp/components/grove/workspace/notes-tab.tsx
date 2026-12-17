"use client";

import { useEffect, useRef, useState } from "react";
import {
  ArrowDownIcon,
  CopyIcon,
  MoreHorizontalIcon,
  PaperclipIcon,
  PencilIcon,
  PlusIcon,
  StickyNoteIcon,
  Trash2Icon,
} from "lucide-react";
import { toast } from "sonner";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { ErrorState } from "@/components/elements/error-state";
import { AttachmentFile } from "@/components/grove/attachment-file";
import { CardGrid, CardShell } from "@/components/grove/card";
import { RelativeTime } from "@/components/grove/relative-time";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { noteTints, toggleTask } from "@/lib/grove/adapters";
import { attachmentError } from "@/lib/grove/adapters/attachments";
import type { NoteFileView, NoteView } from "@/lib/grove/api";
import {
  useAttachNoteFile,
  useDeleteNote,
  useDetachNoteFile,
  useNotes,
  useSaveNote,
} from "@/lib/grove/hooks";
import { cn } from "@/lib/utils";

import { AgentMessageBody } from "./agent-message";
import { NoteFileViewer } from "./artifact-viewer";
import { CodeBlock } from "./code-block";
import { clampStyle, showsToggle, useUserMessageCollapse } from "./user-message";

/** One reading column: notes are prose, and a second column breaks newest-first. */
const COLUMN = "mx-auto flex w-full max-w-2xl min-w-0 flex-col gap-3";

/** How long typing must pause before the draft is saved. */
const AUTOSAVE_MS = 700;

/** How much of a long note shows before the fade: about ten lines of text. */
const CLAMP_HEIGHT = "15rem";

/** How long a deleted note can still be brought back. */
const UNDO_MS = 6000;

/**
 * A person's own sticky notes on one workspace: Markdown text and attached files.
 *
 * They live on the daemon this browser talks to, outside the workspace, and
 * nothing hands them to the workspace's agent. One note is open for editing
 * at a time, and opening another saves the first. A long note is clamped, and
 * one is shown in full at a time, so the list stays a list.
 *
 * @param workspaceId The workspace the notes are about.
 */
export function NotesTab({ workspaceId }: { workspaceId: string }) {
  const notes = useNotes(workspaceId);
  const addNote = useSaveNote(workspaceId);
  const deleteNote = useDeleteNote(workspaceId);
  // `fresh` marks the note the top row just made, which takes that row's place.
  const [editing, setEditing] = useState<{ id: string; fresh: boolean } | null>(null);
  // The one long note shown in full. Editing a note expands it too.
  const [expandedId, setExpandedId] = useState<string | null>(null);
  // Notes deleted in this visit: gone from the list at once, and from the
  // daemon when their Undo toast closes.
  const [trashed, setTrashed] = useState<readonly string[]>([]);
  const undoToasts = useRef(new Set<string>());
  const [viewing, setViewing] = useState<{ noteId: string; file: NoteFileView } | null>(null);

  // Leaving the tab ends every undo window: a dismissed toast deletes its note.
  useEffect(() => {
    const toasts = undoToasts.current;
    return () => toasts.forEach((id) => toast.dismiss(id));
  }, []);

  function trash(noteId: string) {
    const toastId = `note-deleted-${noteId}`;
    const restore = () => setTrashed((ids) => ids.filter((id) => id !== noteId));
    let settled = false;
    const settle = (work: () => void) => {
      if (settled) return;
      settled = true;
      undoToasts.current.delete(toastId);
      work();
    };
    const remove = () => settle(() => deleteNote.mutate(noteId, { onError: restore }));
    setTrashed((ids) => [...ids, noteId]);
    undoToasts.current.add(toastId);
    toast("Note deleted", {
      id: toastId,
      duration: UNDO_MS,
      action: { label: "Undo", onClick: () => settle(restore) },
      onAutoClose: remove,
      onDismiss: remove,
    });
  }

  if (notes.isLoading && !notes.data) return <NotesSkeleton />;
  if (notes.isError) {
    return (
      <CardGrid data-testid="notes-tab" data-source="error">
        <ErrorState
          title="Couldn't load notes"
          detail={notes.error.message}
          retrying={notes.isFetching}
          onRetry={() => void notes.refetch()}
        />
      </CardGrid>
    );
  }

  // Tinted before the filter, so hiding a note for its undo window recolours nothing.
  const tints = noteTints(notes.data ?? []);
  const list = (notes.data ?? []).filter((note) => !trashed.includes(note.id));
  return (
    <CardGrid
      data-testid="notes-tab"
      data-source={list.length === 0 ? "empty" : "notes"}
      // Mouse down and not pointer down: a touch scroll must not close the editor.
      onMouseDown={(event) => {
        // A press on the canvas or on another note closes the open one. A menu
        // or a viewer is portalled out of this element, so `contains` skips it.
        const target = event.target as Element;
        if (editing && event.currentTarget.contains(target) && !target.closest("[data-editing]")) {
          setEditing(null);
        }
      }}
    >
      <div className={COLUMN}>
        {!editing?.fresh && (
          <CardShell>
            <button
              type="button"
              disabled={addNote.isPending}
              // The note exists on the daemon before anyone types, so a file
              // can be pasted into a brand-new note like any other.
              onClick={() =>
                addNote.mutate(
                  { noteId: null, body: "" },
                  { onSuccess: (made) => made[0] && setEditing({ id: made[0].id, fresh: true }) },
                )
              }
              className="flex w-full items-center gap-2 p-3 text-start text-base text-content-tertiary transition-colors hover:bg-muted/50 hover:text-content-secondary focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
              data-testid="new-note"
            >
              <PlusIcon aria-hidden className="size-4 shrink-0" />
              Write a note…
            </button>
          </CardShell>
        )}

        {list.length === 0 && (
          <Alert>
            <StickyNoteIcon aria-hidden />
            <AlertTitle>No notes yet</AlertTitle>
            <AlertDescription>
              <p className="text-xs text-content-tertiary">
                Notes are yours. They stay on this host and are never shown to the agent.
              </p>
            </AlertDescription>
          </Alert>
        )}

        {list.map((note) => (
          <NoteCard
            key={note.id}
            workspaceId={workspaceId}
            note={note}
            tint={tints.get(note.id) ?? 0}
            editing={editing?.id === note.id}
            expanded={expandedId === note.id}
            onExpand={(open) => setExpandedId(open ? note.id : null)}
            onEdit={() => {
              setEditing({ id: note.id, fresh: false });
              setExpandedId(note.id);
            }}
            onClose={() => setEditing(null)}
            onDelete={() => trash(note.id)}
            onOpenFile={(file) => setViewing({ noteId: note.id, file })}
          />
        ))}
      </div>

      <NoteFileViewer
        workspaceId={workspaceId}
        noteId={viewing?.noteId ?? null}
        file={viewing?.file ?? null}
        onClose={() => setViewing(null)}
      />
    </CardGrid>
  );
}

/**
 * One note: when it was written, its options, then its text and its files.
 *
 * The card has no header band and no mode switch. Clicking the text edits it
 * in place, and everything else a note can do sits behind one options button.
 *
 * @param tint Which of the theme's note tints the card's surface takes.
 * @param editing Whether this is the note open for editing.
 * @param expanded Whether this note is the one shown in full.
 * @param onExpand Show this note in full, or clamp it again.
 * @param onEdit Open this note for editing.
 * @param onClose Close this note's editor.
 * @param onDelete Delete this note, with a chance to undo.
 * @param onOpenFile Open one of the note's files in the viewer.
 */
function NoteCard({
  workspaceId,
  note,
  tint,
  editing,
  expanded,
  onExpand,
  onEdit,
  onClose,
  onDelete,
  onOpenFile,
}: {
  workspaceId: string;
  note: NoteView;
  tint: number;
  editing: boolean;
  expanded: boolean;
  onExpand: (open: boolean) => void;
  onEdit: () => void;
  onClose: () => void;
  onDelete: () => void;
  onOpenFile: (file: NoteFileView) => void;
}) {
  const saveNote = useSaveNote(workspaceId);
  const attachFile = useAttachNoteFile(workspaceId);
  const detachFile = useDetachNoteFile(workspaceId);
  const picker = useRef<HTMLInputElement>(null);
  // The text being saved, not the text last read: a ticked task or a closed
  // editor shows its result at once instead of the old text for one round trip.
  const body = saveNote.isPending ? saveNote.variables.body : note.body;
  // An edit a minute or more after writing is worth a second date; a save while writing is not.
  const edited = Date.parse(note.updated_at) - Date.parse(note.created_at) >= 60_000;

  function upload(files: File[]) {
    for (const file of files) {
      const refusal = attachmentError(file);
      if (refusal) toast.error(refusal);
      else attachFile.mutate({ noteId: note.id, file });
    }
  }

  const files = note.files.length > 0 && (
    <div className="flex flex-wrap gap-2">
      {note.files.map((file) => (
        <AttachmentFile
          key={file.id}
          name={file.name}
          size={file.size}
          // One job per state: a file opens while reading and comes off while editing.
          onOpen={editing ? undefined : () => onOpenFile(file)}
          onRemove={editing ? () => detachFile.mutate({ noteId: note.id, fileId: file.id }) : undefined}
        />
      ))}
    </div>
  );

  // Nothing to show: a new note abandoned unwritten, on its way to being deleted.
  if (!editing && !body.trim() && note.files.length === 0) return null;

  return (
    <CardShell
      data-testid="note-card"
      data-editing={editing || undefined}
      data-tint={tint}
      // `note-card` (globals.css) tints the surface, and steps the card's edge
      // while its text is edited.
      className="note-card gap-2 p-3"
    >
      <div className="flex min-h-6 items-center justify-between gap-2">
        <span className="min-w-0 truncate text-xs text-content-tertiary">
          <RelativeTime iso={note.created_at} />
          {edited && (
            <>
              {" · edited "}
              <RelativeTime iso={note.updated_at} />
            </>
          )}
        </span>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <TooltipIconButton
              tooltip="Note options"
              className="min-h-[24px] min-w-[24px] shrink-0 text-content-tertiary hover:text-content-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
              data-testid="note-options"
            >
              <MoreHorizontalIcon />
            </TooltipIconButton>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" data-testid="note-menu">
            {!editing && (
              <DropdownMenuItem onSelect={onEdit}>
                <PencilIcon aria-hidden />
                Edit
              </DropdownMenuItem>
            )}
            <DropdownMenuItem onSelect={() => picker.current?.click()}>
              <PaperclipIcon aria-hidden />
              Attach file…
            </DropdownMenuItem>
            <DropdownMenuItem
              disabled={!body.trim()}
              onSelect={() =>
                void navigator.clipboard.writeText(body).then(
                  () => toast("Note copied"),
                  () => toast.error("Could not copy the note"),
                )
              }
            >
              <CopyIcon aria-hidden />
              Copy
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={onDelete} data-testid="note-delete">
              <Trash2Icon aria-hidden />
              Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {editing ? (
        <NoteEditor
          workspaceId={workspaceId}
          note={note}
          body={body}
          saveNote={saveNote}
          onClose={onClose}
          onUpload={upload}
          onAttach={() => picker.current?.click()}
        >
          {files}
        </NoteEditor>
      ) : (
        <>
          <NoteBody
            body={body}
            expanded={expanded}
            onExpand={onExpand}
            onEdit={onEdit}
            onTick={(ticked) => saveNote.mutate({ noteId: note.id, body: ticked })}
          />
          {files}
        </>
      )}

      <input
        ref={picker}
        type="file"
        multiple
        hidden
        onChange={(event) => {
          upload(Array.from(event.target.files ?? []));
          // Cleared so picking the same file twice fires a change again.
          event.target.value = "";
        }}
      />
    </CardShell>
  );
}

/**
 * A note's rendered text. A click edits it, and a task checkbox ticks in place.
 *
 * A long note is clamped the way a long prompt is in the transcript, with the
 * same fade and the same "Show more", so several notes stay in view together.
 *
 * @param body The note's Markdown source.
 * @param expanded Whether the note is shown in full.
 * @param onExpand Show the note in full, or clamp it again.
 * @param onEdit Open the note for editing.
 * @param onTick Save the Markdown with one task item flipped.
 */
function NoteBody({
  body,
  expanded,
  onExpand,
  onEdit,
  onTick,
}: {
  body: string;
  expanded: boolean;
  onExpand: (open: boolean) => void;
  onEdit: () => void;
  onTick: (body: string) => void;
}) {
  // The transcript's own measurement. Its toggle state is unused: which note
  // is open belongs to the tab, because opening one closes the others.
  const { ref: region, overflowing } = useUserMessageCollapse();

  // The renderer draws task checkboxes disabled and has no seam to change
  // that, so this region enables them, including ones that render later.
  useEffect(() => {
    const root = region.current;
    if (!root) return;
    const enable = () => {
      for (const box of root.querySelectorAll<HTMLInputElement>("input[type=checkbox]:disabled")) {
        box.disabled = false;
      }
    };
    enable();
    const observer = new MutationObserver(enable);
    observer.observe(root, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, []);

  return (
    <>
      <div
        ref={region}
        className="note-body min-w-0 cursor-text"
        data-testid="note-body"
        data-collapsed={!expanded}
        style={clampStyle(!expanded, overflowing, CLAMP_HEIGHT)}
        onClick={(event) => {
          // A link, a checkbox or a copy button keeps its own job, and a drag
          // that selected text was not a request to edit.
          if ((event.target as Element).closest("a, button, input")) return;
          if (!window.getSelection()?.isCollapsed) return;
          onEdit();
        }}
        onChange={(event) => {
          const boxes = Array.from(event.currentTarget.querySelectorAll("input[type=checkbox]"));
          const ticked = toggleTask(body, boxes.indexOf(event.target as unknown as HTMLInputElement), boxes.length);
          // Source and render disagree on the tasks: let the reader fix the text.
          if (ticked === null) onEdit();
          else onTick(ticked);
        }}
      >
        {body.trim() ? (
          // The app's one safe Markdown composition: react-markdown, which
          // renders raw HTML as text and drops every URL scheme but http(s).
          <AgentMessageBody text={body} />
        ) : (
          <p className="text-base text-content-tertiary">Add text…</p>
        )}
      </div>
      {showsToggle(overflowing, expanded) && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={expanded}
          onClick={(event) => {
            const card = event.currentTarget.closest("[data-tint]");
            onExpand(!expanded);
            // Another note folding above this one moves it; keep it in view.
            requestAnimationFrame(() => card?.scrollIntoView({ block: "nearest" }));
          }}
          className="h-6 gap-1 self-end px-2 text-xs font-normal text-content-tertiary"
          data-testid="note-toggle"
        >
          {expanded ? "Show less" : "Show more"}
          <ArrowDownIcon aria-hidden className={cn("size-3.5", expanded && "rotate-180")} />
        </Button>
      )}
    </>
  );
}

/**
 * A note's text in a bare textarea inside its card, saved without being asked.
 *
 * The Markdown is highlighted by the app's one highlighter, `CodeBlock`,
 * drawn under a textarea whose own text is transparent. `.note-editor`
 * (globals.css) gives both layers one set of text metrics, so every character
 * sits on its coloured twin. A long note scrolls inside the editor, so "Done"
 * stays in view.
 * shortcut: the whole note is highlighted again on every keystroke, highlight by block if long notes lag.
 *
 * The draft is saved when typing pauses and again when the editor goes away
 * for any reason: "Done", Escape, a press elsewhere, another note opening, or
 * the work panel unmounting this tab. A blur handler cannot do that last job,
 * because the tab switches on mousedown and the textarea is gone before it
 * blurs. A note left with no text and no files is deleted instead of saved.
 *
 * @param note The note being edited.
 * @param body The text the editor opens with.
 * @param saveNote The card's save, which outlives this editor so the card can
 *   show the text a closing save is still sending.
 * @param onClose Close the editor; unmounting it is what saves.
 * @param onUpload Attach files pasted into the text.
 * @param onAttach Open the file picker.
 * @param children The note's files, shown between the text and the controls.
 */
function NoteEditor({
  workspaceId,
  note,
  body,
  saveNote,
  onClose,
  onUpload,
  onAttach,
  children,
}: {
  workspaceId: string;
  note: NoteView;
  body: string;
  saveNote: ReturnType<typeof useSaveNote>;
  onClose: () => void;
  onUpload: (files: File[]) => void;
  onAttach: () => void;
  children: React.ReactNode;
}) {
  const deleteNote = useDeleteNote(workspaceId);
  const [draft, setDraft] = useState(body);
  const field = useRef<HTMLTextAreaElement>(null);
  // What the daemon was last sent, so an unchanged draft is never sent twice.
  // Null after a failed save, so the next attempt always goes out.
  const sent = useRef<string | null>(body);

  function save() {
    if (draft === sent.current) return;
    sent.current = draft;
    saveNote.mutate(
      { noteId: note.id, body: draft },
      {
        onError: () => {
          sent.current = null;
        },
      },
    );
  }
  function finish() {
    if (draft.trim() || note.files.length > 0) save();
    else deleteNote.mutate(note.id);
  }
  // Timers and the cleanup must see the newest draft, and an effect that
  // re-ran on every keystroke would finish on every keystroke.
  const latest = useRef({ save, finish });
  useEffect(() => {
    latest.current = { save, finish };
  });

  useEffect(() => {
    const timer = setTimeout(() => latest.current.save(), AUTOSAVE_MS);
    return () => clearTimeout(timer);
  }, [draft]);

  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    // Editing continues where the text ends, not at its first character, and
    // the controls under a long note must not open below the fold.
    field.current?.setSelectionRange(field.current.value.length, field.current.value.length);
    field.current?.closest("[data-editing]")?.scrollIntoView({ block: "nearest" });
    return () => {
      mounted.current = false;
      // Development mounts every effect twice. Only an editor that is still
      // gone a tick later was really closed.
      queueMicrotask(() => {
        if (!mounted.current) latest.current.finish();
      });
    };
  }, []);

  const status = saveNote.isError
    ? "Not saved"
    : saveNote.isPending || draft !== sent.current
      ? "Saving…"
      : saveNote.isSuccess
        ? "Saved"
        : null;

  return (
    <>
      <div className="note-editor max-h-[60dvh] min-w-0 overflow-y-auto">
        <div className="relative min-h-16">
          <div aria-hidden>
            {/* A final newline draws no line of its own, and the caret needs one to sit on. */}
            <CodeBlock code={draft.endsWith("\n") ? `${draft} ` : draft} language="markdown" />
          </div>
          <textarea
            ref={field}
            autoFocus
            aria-label="Note"
            placeholder="Write a note. Markdown works, and a pasted file is attached."
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              const finished = event.key === "Escape" || (event.key === "Enter" && (event.metaKey || event.ctrlKey));
              if (!finished) return;
              event.preventDefault();
              onClose();
            }}
            onPaste={(event) => {
              const pasted = Array.from(event.clipboardData.files);
              if (pasted.length === 0) return;
              // Only a file paste is taken over; pasted text lands in the textarea.
              event.preventDefault();
              onUpload(pasted);
            }}
            // No outline of its own: the card around it takes the focus edge.
            className="absolute inset-0 size-full resize-none overflow-hidden outline-none"
          />
        </div>
      </div>
      {children}
      <div className="flex items-center gap-2">
        <TooltipIconButton
          tooltip="Attach file"
          className="min-h-[24px] min-w-[24px] shrink-0 text-content-tertiary hover:text-content-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
          onClick={onAttach}
        >
          <PaperclipIcon />
        </TooltipIconButton>
        <span className="min-w-0 flex-1 truncate text-end text-xs text-content-tertiary" data-testid="note-status">
          {status}
        </span>
        <Button type="button" variant="outline" size="xs" className="min-h-[24px]" onClick={onClose}>
          Done
        </Button>
      </div>
    </>
  );
}

/** Loading stand-in: the new-note row and two notes, in the real anatomy. */
function NotesSkeleton() {
  return (
    <CardGrid data-testid="notes-tab" data-source="loading" aria-hidden>
      <div className={COLUMN}>
        {[0, 1, 2].map((index) => (
          <CardShell key={index} className="gap-2 p-3">
            <Skeleton className="h-3 w-20" />
            {index > 0 && <Skeleton className="h-3.5 w-full" />}
            {index > 0 && <Skeleton className="h-3.5 w-3/4" />}
          </CardShell>
        ))}
      </div>
    </CardGrid>
  );
}
