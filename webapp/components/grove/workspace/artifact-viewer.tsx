"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useTheme } from "next-themes";
import {
  DownloadIcon,
  ExternalLinkIcon,
  PrinterIcon,
  RefreshCcwDotIcon,
  RefreshCwIcon,
  SearchIcon,
  XIcon,
  ZoomInIcon,
  ZoomOutIcon,
} from "lucide-react";
import type { FileViewerHandle, ViewerState, ViewerViewState } from "@file-viewer/react-full";
import type { UseQueryResult } from "@tanstack/react-query";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { ErrorState } from "@/components/elements/error-state";
import { DiagramFrame, DiagramPageTabs, useDiagramStage } from "@/components/grove/gallery/diagram-stage";
import { saveBlob } from "@/components/grove/gallery/gallery-renderer";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { artifactHref, artifactIsDiagram, artifactName, artifactViewerType } from "@/lib/grove/adapters";
import type { ArtifactRef } from "@/lib/grove/api";
import {
  useArtifactAutoRefresh,
  useArtifactContent,
  useAttachmentContent,
  useNoteFileContent,
} from "@/lib/grove/hooks";

import { resolvedDrawioBase } from "./diagram-config";
import { FileTypeIcon } from "./file-type-icon";

// Client-only and lazy: the viewer builds a shadow root and loads each format's
// renderer on demand, so neither the server render nor a page that never opens
// an artifact pays for it. The FULL package: every renderer is registered, and
// their Worker/WASM/font assets are served from `public/file-viewer/` (copied
// by `npm run assets:viewer`, see webapp/CLAUDE.md for what is left out).
const FileViewer = dynamic(() => import("@file-viewer/react-full").then((m) => m.FileViewer), {
  ssr: false,
  loading: () => <Skeleton className="absolute inset-0" aria-hidden />,
});

/** The shell header's own icon target, so a viewer's controls match the toggles beside them. */
const TOOL = "header-toggle shrink-0";

/** What the controls need to know about the document on screen. Flat, so it compares cheaply. */
interface ViewerView {
  readonly ready: boolean;
  /** The zoom label, or `null` for a format that does not zoom. */
  readonly zoom: string | null;
  readonly canZoomIn: boolean;
  readonly canZoomOut: boolean;
  readonly canPrint: boolean;
  /** Search hits, and the 1-based hit the reader is on. */
  readonly matches: number;
  readonly match: number;
}

const IDLE_VIEW: ViewerView = {
  ready: false,
  zoom: null,
  canZoomIn: false,
  canZoomOut: false,
  canPrint: false,
  matches: 0,
  match: 0,
};

function viewOf(state: ViewerState): ViewerView {
  const zooms = state.availability?.zoom ?? false;
  const matches = state.search?.total ?? 0;
  return {
    ready: state.ready,
    zoom: zooms ? (state.zoom?.label ?? null) : null,
    canZoomIn: zooms && (state.zoom?.canZoomIn ?? false),
    canZoomOut: zooms && (state.zoom?.canZoomOut ?? false),
    canPrint: state.availability?.print ?? false,
    matches,
    match: matches > 0 ? (state.search?.currentIndex ?? -1) + 1 : 0,
  };
}

/** The link between a viewer's controls, drawn in a header, and its document, drawn in the body. */
export interface ViewerStage {
  /** The mounted file viewer, or `null` for a diagram and while nothing is mounted. */
  readonly handle: FileViewerHandle | null;
  readonly setHandle: (handle: FileViewerHandle | null) => void;
  readonly view: ViewerView;
  readonly onState: (state: ViewerState) => void;
}

/**
 * State one viewer's header and body share.
 *
 * The file viewer reports state on every scroll. Only a change the controls
 * show is kept, so reading a document does not re-render its header.
 */
export function useViewerStage(): ViewerStage {
  const [handle, setHandle] = useState<FileViewerHandle | null>(null);
  const [view, setView] = useState(IDLE_VIEW);
  const onState = useCallback((state: ViewerState) => {
    const next = viewOf(state);
    setView((held) =>
      (Object.keys(next) as (keyof ViewerView)[]).every((key) => held[key] === next[key]) ? held : next,
    );
  }, []);
  return { handle, setHandle, view, onState };
}

/**
 * One file artifact, read-only, in a lightbox.
 *
 * A `.drawio` goes to the same chromeless draw.io frame the gallery uses.
 * Everything else goes to `@file-viewer/react-full`: Office, PDF, spreadsheets
 * and CSV, archives, email, ebooks, Markdown, code, images and media, all
 * rendered in the browser with HTML sanitized.
 *
 * The bytes are read each time the dialog opens. Refresh reads them again, and
 * auto-refresh follows the file: the artifact is a pointer to a file the agent
 * may still be writing.
 */
export function ArtifactViewer({
  workspaceId,
  artifact,
  detail,
  onClose,
}: {
  workspaceId: string;
  artifact: ArtifactRef | null;
  /** The location line beside the title, already made relative by the caller. */
  detail: string;
  onClose: () => void;
}): React.ReactNode {
  const [auto, setAuto] = useArtifactAutoRefresh();
  const content = useArtifactContent(workspaceId, artifact?.id ?? null, auto);
  return (
    <FileViewerDialog
      open={artifact !== null}
      title={artifact ? artifactName(artifact) : ""}
      detail={detail}
      name={artifact ? fileName(artifact.target) : ""}
      diagram={artifact !== null && artifactIsDiagram(artifact)}
      content={content}
      auto={{ on: auto, set: setAuto }}
      href={artifact ? artifactHref(workspaceId, artifact) : undefined}
      onClose={onClose}
    />
  );
}

/** A file a person attached to a message, in the same lightbox an artifact opens in. */
export function AttachmentViewer({
  workspaceId,
  attachment,
  onClose,
}: {
  workspaceId: string;
  /** The upload's id and file name, or null while nothing is open. */
  attachment: { id: string; name: string } | null;
  onClose: () => void;
}): React.ReactNode {
  const content = useAttachmentContent(workspaceId, attachment?.id ?? null);
  return (
    <FileViewerDialog
      open={attachment !== null}
      title={attachment?.name ?? ""}
      detail="Attached to this message"
      name={attachment?.name ?? ""}
      diagram={attachment?.name.endsWith(".drawio") ?? false}
      content={content}
      onClose={onClose}
    />
  );
}

/**
 * A file attached to a note, in the same lightbox an artifact opens in.
 *
 * @param workspaceId The workspace the note belongs to.
 * @param noteId The note holding the file, or null while nothing is open.
 * @param file The attached file's id and name, or null while nothing is open.
 * @param onClose Called when the reader closes the dialog.
 */
export function NoteFileViewer({
  workspaceId,
  noteId,
  file,
  onClose,
}: {
  workspaceId: string;
  noteId: string | null;
  file: { id: string; name: string } | null;
  onClose: () => void;
}): React.ReactNode {
  const content = useNoteFileContent(workspaceId, noteId, file?.id ?? null);
  return (
    <FileViewerDialog
      open={file !== null}
      title={file?.name ?? ""}
      detail="Attached to this note"
      name={file?.name ?? ""}
      diagram={file?.name.endsWith(".drawio") ?? false}
      content={content}
      onClose={onClose}
    />
  );
}

/** The lightbox itself: whoever fetched the bytes, they render the same way. */
function FileViewerDialog({
  open,
  title,
  detail,
  name,
  diagram,
  content,
  auto,
  href,
  onClose,
}: {
  open: boolean;
  title: string;
  detail: string;
  name: string;
  diagram: boolean;
  content: UseQueryResult<Blob>;
  auto?: AutoRefresh;
  href?: string;
  onClose: () => void;
}): React.ReactNode {
  const stage = useViewerStage();
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) onClose(); }}>
      <DialogContent
        showCloseButton={false}
        className="flex h-[92dvh] w-[96vw] max-w-[96vw] flex-col gap-0 overflow-hidden p-0 sm:max-w-[96vw]"
        data-testid="artifact-viewer"
      >
        {/* One band, the shell header's own: a title, where the file is, and its controls. */}
        <div className="workspace-header flex min-w-0 shrink-0 items-center gap-2 border-b border-border pr-2 pl-4">
          <FileTypeIcon path={name} />
          <DialogTitle className="max-w-[40%] shrink-0 truncate text-sm leading-normal font-normal text-content-primary">
            {title}
          </DialogTitle>
          <DialogDescription className="min-w-0 flex-1 truncate font-mono text-xs text-content-tertiary">
            {detail}
          </DialogDescription>
          <ViewerControls content={content} name={name} stage={stage} auto={auto} href={href} />
          <DialogClose asChild>
            <TooltipIconButton tooltip="Close" className={TOOL} data-testid="artifact-viewer-close">
              <XIcon className="size-4" />
            </TooltipIconButton>
          </DialogClose>
        </div>
        <ViewerBody content={content} name={name} diagram={diagram} stage={stage} onClose={onClose} />
      </DialogContent>
    </Dialog>
  );
}

/** The auto-refresh choice and its setter, for a file that can change. */
interface AutoRefresh {
  readonly on: boolean;
  readonly set: (on: boolean) => void;
}

/**
 * A viewer's controls: find, zoom, print, download, refresh, auto-refresh and
 * open in a new tab.
 *
 * Grove draws these and the file viewer's own toolbar stays hidden, so the
 * lightbox and the artifact page carry one header band in the app's own type
 * and icons. A control shows only when the document on screen supports it.
 *
 * @param auto Present for a file that can change, so the toggle is offered.
 * @param href Present where the document has a page of its own to open.
 */
export function ViewerControls({
  content,
  name,
  stage,
  auto,
  href,
}: {
  content: UseQueryResult<Blob>;
  name: string;
  stage: ViewerStage;
  auto?: AutoRefresh;
  href?: string;
}): React.ReactNode {
  const { handle, view } = stage;
  const blob = content.data;
  return (
    <div className="flex shrink-0 items-center gap-0.5" data-testid="artifact-viewer-controls">
      {/* Reading tools give way first on a narrow screen; the file's own actions stay. */}
      {/* Mounted for as long as there is a viewer, not only while it is ready:
          a search makes it busy, and an unmount would drop the open find field. */}
      {handle ? (
        <div className="hidden items-center gap-0.5 md:flex">
          <FindControl handle={handle} view={view} />
          {view.zoom !== null ? (
            <>
              <TooltipIconButton
                tooltip="Zoom out"
                className={TOOL}
                disabled={!view.canZoomOut}
                onClick={() => void handle.zoomOut()}
              >
                <ZoomOutIcon className="size-4" />
              </TooltipIconButton>
              <Button
                variant="ghost"
                size="sm"
                title="Reset zoom"
                className="min-w-12 px-1 text-xs text-content-secondary tabular-nums"
                onClick={() => void handle.resetZoom()}
                data-testid="artifact-viewer-zoom"
              >
                {view.zoom}
              </Button>
              <TooltipIconButton
                tooltip="Zoom in"
                className={TOOL}
                disabled={!view.canZoomIn}
                onClick={() => void handle.zoomIn()}
              >
                <ZoomInIcon className="size-4" />
              </TooltipIconButton>
            </>
          ) : null}
          {view.canPrint ? (
            <TooltipIconButton tooltip="Print" className={TOOL} onClick={() => void handle.printRenderedHtml()}>
              <PrinterIcon className="size-4" />
            </TooltipIconButton>
          ) : null}
        </div>
      ) : null}
      <TooltipIconButton
        tooltip="Download"
        className={TOOL}
        disabled={!blob}
        onClick={() => blob && saveBlob(blob, name)}
        data-testid="artifact-viewer-download"
      >
        <DownloadIcon className="size-4" />
      </TooltipIconButton>
      <TooltipIconButton
        tooltip="Refresh"
        className={TOOL}
        disabled={content.isFetching && !auto?.on}
        onClick={() => void content.refetch()}
        data-testid="artifact-viewer-refresh"
      >
        {/* A background poll is not news; only a refresh the reader asked for spins. */}
        <RefreshCwIcon className={content.isFetching && !auto?.on ? "size-4 animate-spin" : "size-4"} />
      </TooltipIconButton>
      {auto ? (
        <Button
          variant={auto.on ? "secondary" : "ghost"}
          size="sm"
          aria-pressed={auto.on}
          title={auto.on ? "Following the file. Click to stop." : "Reload when the file changes"}
          className="gap-1.5 px-2 text-xs"
          onClick={() => auto.set(!auto.on)}
          data-testid="artifact-viewer-auto"
        >
          <RefreshCcwDotIcon aria-hidden className="size-4" />
          <span className="hidden sm:inline">Auto-refresh</span>
          <span className="sr-only sm:hidden">Auto-refresh</span>
        </Button>
      ) : null}
      {href ? (
        <TooltipIconButton asChild tooltip="Open in new tab" className={TOOL}>
          <a href={href} target="_blank" rel="noopener noreferrer" data-testid="artifact-viewer-new-tab">
            <ExternalLinkIcon className="size-4" />
          </a>
        </TooltipIconButton>
      ) : null}
    </div>
  );
}

/** Find in the document: closed it is one icon, open it is a field and a hit count. */
function FindControl({ handle, view }: { handle: FileViewerHandle; view: ViewerView }): React.ReactNode {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  /** The text the hits on screen belong to: Enter on the same text steps to the next hit. */
  const searched = useRef("");

  if (!open) {
    return (
      <TooltipIconButton tooltip="Find in document" className={TOOL} onClick={() => setOpen(true)}>
        <SearchIcon className="size-4" />
      </TooltipIconButton>
    );
  }
  return (
    <form
      className="flex items-center gap-1"
      onSubmit={(event) => {
        event.preventDefault();
        const text = query.trim();
        if (text === "") return;
        if (text === searched.current) return void handle.nextSearchResult();
        searched.current = text;
        void handle.searchDocument(text);
      }}
    >
      <Input
        autoFocus
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== "Enter" || !event.shiftKey) return;
          event.preventDefault();
          void handle.previousSearchResult();
        }}
        placeholder="Find"
        aria-label="Find in document"
        className="h-7 w-40 text-xs md:text-xs"
        data-testid="artifact-viewer-find"
      />
      <span className="min-w-8 text-center text-xs text-content-tertiary tabular-nums" aria-live="polite">
        {view.match}/{view.matches}
      </span>
      <TooltipIconButton
        type="button"
        tooltip="Close find"
        className={TOOL}
        onClick={() => {
          searched.current = "";
          setQuery("");
          setOpen(false);
          void handle.clearDocumentSearch();
        }}
      >
        <XIcon className="size-4" />
      </TooltipIconButton>
    </form>
  );
}

/** The document, or what stands in for it while it loads or after it failed. */
export function ViewerBody({
  content,
  name,
  diagram,
  stage,
  onClose,
}: {
  content: UseQueryResult<Blob>;
  name: string;
  diagram: boolean;
  stage: ViewerStage;
  /** Where "this cannot be shown" leads: closing the lightbox, or leaving the page. */
  onClose: () => void;
}): React.ReactNode {
  if (content.isError) {
    return (
      <div className="relative min-h-0 flex-1 overflow-hidden p-4">
        <ErrorState
          title="Couldn't open this file"
          detail={content.error.message}
          retrying={content.isFetching}
          onRetry={() => void content.refetch()}
        />
      </div>
    );
  }
  if (!content.data) {
    return (
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <Skeleton className="absolute inset-0" aria-hidden />
      </div>
    );
  }
  return diagram ? (
    <DiagramBody blob={content.data} name={name} onClose={onClose} />
  ) : (
    <FileBody blob={content.data} name={name} stage={stage} />
  );
}

function DiagramBody({ blob, name, onClose }: { blob: Blob; name: string; onClose: () => void }) {
  const base = resolvedDrawioBase();
  const [xml, setXml] = useState<string>();
  useEffect(() => {
    let live = true;
    void blob.text().then((text) => {
      if (live) setXml(text);
    });
    return () => {
      live = false;
    };
  }, [blob]);
  const stage = useDiagramStage(base, xml, name);

  return (
    <>
      <DiagramPageTabs stage={stage} testId="artifact-viewer-page" />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        {base === null ? (
          <ErrorState
            title="No diagram viewer is configured"
            detail="NEXT_PUBLIC_GROVE_DRAWIO_URL is set to a value this app will not load."
            retrying={false}
            onRetry={onClose}
          />
        ) : (
          <DiagramFrame stage={stage} frameKey={name} title={`Diagram ${name}`} testId="artifact-viewer-frame" />
        )}
      </div>
    </>
  );
}

function FileBody({ blob, name, stage }: { blob: Blob; name: string; stage: ViewerStage }) {
  const { resolvedTheme } = useTheme();
  const { setHandle, onState } = stage;
  // A stable `File` per fetch: a new object every render would reload the viewer.
  const file = useMemo(() => new File([blob], name), [blob, name]);
  // Stable too: the full component re-derives its asset options from this object.
  // Its own toolbar is off (`ViewerControls` draws the controls) and its page
  // takes the app's surface, so the document sits in the lightbox, not in a frame.
  const options = useMemo(
    () => ({
      theme: resolvedTheme === "dark" ? ("dark" as const) : ("light" as const),
      locale: "en" as const,
      toolbar: false,
      ui: { density: "compact" as const, surfaceBackground: "var(--background)" },
    }),
    [resolvedTheme],
  );

  const viewer = useRef<FileViewerHandle | null>(null);
  const attach = useCallback(
    (handle: FileViewerHandle | null) => {
      viewer.current = handle;
      setHandle(handle);
    },
    [setHandle],
  );
  // A refreshed file reloads from the top. Note where the reader was as the old
  // bytes leave, and put them back once the new ones are drawn.
  const place = useRef<ViewerViewState | null>(null);
  useEffect(
    () => () => {
      place.current = viewer.current?.getViewState() ?? null;
    },
    [file],
  );
  // Stable identity is load-bearing: the viewer reloads when this prop changes.
  const onStateChange = useCallback(
    (state: ViewerState) => {
      onState(state);
      if (!state.ready || state.loading || place.current === null) return;
      void viewer.current?.applyViewState(place.current);
      place.current = null;
    },
    [onState],
  );

  return (
    <div className="relative min-h-0 flex-1 overflow-hidden" data-testid="artifact-viewer-file">
      <FileViewer
        ref={attach}
        file={file}
        filename={name}
        type={artifactViewerType(name)}
        style={{ height: "100%" }}
        options={options}
        onStateChange={onStateChange}
      />
    </div>
  );
}

function fileName(target: string): string {
  return target.slice(target.lastIndexOf("/") + 1);
}
