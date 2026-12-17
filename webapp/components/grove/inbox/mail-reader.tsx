"use client";

import "./mail-reader.css";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  ArchiveIcon,
  ArchiveRestoreIcon,
  ArrowLeftIcon,
  ArrowUpRightIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  ChevronsDownUpIcon,
  ChevronsUpDownIcon,
  FlagIcon,
  InfoIcon,
  MailIcon,
  PinIcon,
  PinOffIcon,
  QuoteIcon,
  ReplyIcon,
} from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { ErrorState } from "@/components/elements/error-state";
import { ArtifactViewer, AttachmentViewer } from "@/components/grove/workspace/artifact-viewer";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import {
  displayLabels,
  isHighPriority,
  openQuestionMessage,
  questionLetterFor,
  type MailRecipient,
  type QuestionPick,
  type SendOutcomeMessage,
} from "@/lib/grove/adapters/inbox";
import type { ArtifactRef, InboxMessageView, InboxThreadView, MailboxFile } from "@/lib/grove/api";
import { PaneToggleSlot } from "@/components/grove/shell/pane-toggle";
import { LabelMenu, MailLabel } from "./label-menu";
import { MailDetails } from "./mail-details";
import { MailLetter } from "./mail-letter";
import { ReplyEditor } from "./reply-editor";
import type { MailFilesController } from "./use-mail-files";

/** Older letters a thread shows as rows before it folds the middle ones behind a count. */
const FOLD_OVER = 3;
/** Reader container width (px) at which the details side column opens automatically. */
const DETAILS_AUTO_WIDTH = 920;
const STAR_STORAGE_PREFIX = "grove-mail-stars:";

function starStorageKey(userSubject: string | undefined, threadId: string): string {
  const owner = userSubject?.trim() || "local";
  return `${STAR_STORAGE_PREFIX}${owner}:${threadId}`;
}

function readStarredIds(userSubject: string | undefined, threadId: string): Set<string> {
  if (typeof window === "undefined" || !threadId) return new Set();
  try {
    const raw = window.localStorage.getItem(starStorageKey(userSubject, threadId));
    if (!raw) return new Set();
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((item): item is string => typeof item === "string"));
  } catch {
    return new Set();
  }
}

function writeStarredIds(
  userSubject: string | undefined,
  threadId: string,
  ids: ReadonlySet<string>,
): void {
  if (typeof window === "undefined" || !threadId) return;
  const key = starStorageKey(userSubject, threadId);
  try {
    if (ids.size === 0) {
      window.localStorage.removeItem(key);
    } else {
      window.localStorage.setItem(key, JSON.stringify(Array.from(ids)));
    }
  } catch {
    // Private browsing or storage quota errors never block reading mail.
  }
}

export interface MailReaderProps {
  readonly thread: InboxThreadView | undefined;
  readonly recipient: MailRecipient | null;
  readonly userLabel?: string;
  readonly userSubject?: string;
  readonly loading: boolean;
  readonly error: Error | null;
  readonly retrying: boolean;
  readonly position: number | null;
  readonly total: number;
  readonly canPrev: boolean;
  readonly canNext: boolean;
  readonly availableLabels: readonly string[];
  readonly labelMenuOpen: boolean;
  readonly replying: boolean;
  readonly replyBody: string;
  readonly bodyLimitBytes: number;
  readonly replyFiles: MailFilesController;
  readonly replySending: boolean;
  readonly replyOutcome: SendOutcomeMessage | null;
  readonly picks: Readonly<Record<string, QuestionPick>>;
  readonly answerFiles: MailFilesController;
  readonly answerSending: boolean;
  readonly answerOutcome: SendOutcomeMessage | null;
  readonly paneToggleRoom?: boolean;
  readonly onBack: () => void;
  readonly onArchive: (archived: boolean) => void;
  readonly onMarkUnread: () => void;
  readonly onTogglePin: () => void;
  readonly onToggleLabel: (label: string, checked: boolean) => void;
  readonly onToggleHighPriority: (checked: boolean) => void;
  readonly onLabelMenuOpenChange: (open: boolean) => void;
  readonly onPrev: () => void;
  readonly onNext: () => void;
  readonly onStartReply: () => void;
  readonly onQuote?: (body: string) => void;
  readonly onCloseReply: () => void;
  readonly onChangeReplyBody: (next: string) => void;
  readonly onSendReply: () => void;
  readonly onDiscardReply: () => void;
  readonly onChangePick: (questionId: string, next: QuestionPick) => void;
  readonly onSendAnswers: () => void;
  readonly onRetry: () => void;
}

/**
 * Right pane of Grove Inbox: responsive thread toolbar, Gmail's thread of
 * letter rows on one text edge with the newest open, a count that folds the
 * middle of a long thread, per-letter stars, inline Reply, the docked details
 * panel, and existing file viewers.
 *
 * Args:
 *   props: Thread view, recipient metadata, draft controllers, and action callbacks.
 * Returns:
 *   Rendered conversation reader pane.
 */
export function MailReader({
  thread,
  recipient,
  userLabel = "Me",
  userSubject,
  loading,
  error,
  retrying,
  position,
  total,
  canPrev,
  canNext,
  availableLabels,
  labelMenuOpen,
  replying,
  replyBody,
  bodyLimitBytes,
  replyFiles,
  replySending,
  replyOutcome,
  picks,
  answerFiles,
  answerSending,
  answerOutcome,
  paneToggleRoom = false,
  onBack,
  onArchive,
  onMarkUnread,
  onTogglePin,
  onToggleLabel,
  onToggleHighPriority,
  onLabelMenuOpenChange,
  onPrev,
  onNext,
  onStartReply,
  onQuote,
  onCloseReply,
  onChangeReplyBody,
  onSendReply,
  onDiscardReply,
  onChangePick,
  onSendAnswers,
  onRetry,
}: MailReaderProps): ReactNode {
  const threadId = thread?.conversation.thread_id ?? null;
  const messages = thread?.messages ?? [];

  const [olderRevealed, setOlderRevealed] = useState(false);
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [starredIds, setStarredIds] = useState<ReadonlySet<string>>(() => new Set());

  const [wideReader, setWideReader] = useState(false);
  const [detailsOverride, setDetailsOverride] = useState<boolean | null>(null);
  const prevWideRef = useRef<boolean | null>(null);

  const readerRef = useRef<HTMLElement | null>(null);
  const lastThread = useRef<string | null>(null);
  const lastMessage = useRef<string | undefined>(undefined);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const [openArtifact, setOpenArtifact] = useState<ArtifactRef | null>(null);
  const [openUpload, setOpenUpload] = useState<{ id: string; name: string } | null>(null);

  // Measure the READER container itself (not window width) to auto-open Details on wide panes.
  useEffect(() => {
    const el = readerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const sync = (width: number): void => {
      const nextWide = width >= DETAILS_AUTO_WIDTH;
      setWideReader(nextWide);
      if (prevWideRef.current !== null && prevWideRef.current !== nextWide) {
        setDetailsOverride(null);
      }
      prevWideRef.current = nextWide;
    };
    sync(el.getBoundingClientRect().width);
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) sync(entry.contentRect.width);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Load per-letter stars scoped by signed-in user and thread.
  useEffect(() => {
    if (!threadId) {
      setStarredIds(new Set());
      return;
    }
    setStarredIds(readStarredIds(userSubject, threadId));
  }, [userSubject, threadId]);

  const newestId = messages.at(-1)?.id;
  const actionable = openQuestionMessage(messages);
  // As in Gmail, what a person has not dealt with opens with the newest letter:
  // unread mail and a decision that is still waiting.
  const openFirst = messages
    .filter((m) => m.id === newestId || m.id === actionable?.id || (m.direction === "in" && !m.read_at))
    .map((m) => m.id)
    .join("\n");
  // A long thread keeps these two in view around its count.
  const firstId = messages[0]?.id;
  const beforeNewestId = messages.at(-2)?.id;

  // A refetch must not reopen letters the reader deliberately folded.
  useEffect(() => {
    if (!threadId || !newestId) return;
    if (lastThread.current !== threadId) {
      lastThread.current = threadId;
      const open = openFirst.split("\n");
      setExpandedIds(new Set(open));
      // Never start with an open letter hidden behind the count.
      const inView = [firstId, beforeNewestId, newestId];
      setOlderRevealed(open.some((id) => !inView.includes(id)));
      setOpenArtifact(null);
      setOpenUpload(null);
      if (scrollRef.current) scrollRef.current.scrollTop = 0;
    } else if (lastMessage.current !== newestId) {
      setExpandedIds((prev) => new Set(prev).add(newestId));
    }
    lastMessage.current = newestId;
  }, [threadId, newestId, firstId, beforeNewestId, openFirst]);

  const conversation = thread?.conversation;
  const workspaceId = conversation?.workspace.workspace_id ?? "";
  const newestMessage = messages.length > 0 ? messages[messages.length - 1]! : null;
  const olderMessages = messages.length > 1 ? messages.slice(0, -1) : [];

  // Every letter is a row. Only a long thread folds, and like Gmail's it keeps
  // its first letter and the one before the newest in view around the count.
  const folds = olderMessages.length > FOLD_OVER && !olderRevealed;
  const hiddenOlder = folds ? olderMessages.slice(1, -1) : [];
  const decisionHidden = hiddenOlder.some((m) => m.id === actionable?.id);

  const allExpanded = messages.length > 0 && !folds && messages.every((m) => expandedIds.has(m.id));

  const detailsOpen = detailsOverride ?? wideReader;

  const toggleStar = (messageId: string): void => {
    if (!threadId) return;
    const next = new Set(starredIds);
    if (next.has(messageId)) next.delete(messageId);
    else next.add(messageId);
    setStarredIds(next);
    writeStarredIds(userSubject, threadId, next);
  };

  const toggleMessage = (messageId: string): void => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(messageId)) next.delete(messageId);
      else next.add(messageId);
      return next;
    });
  };

  const toggleExpandAll = (): void => {
    if (!newestMessage) return;
    if (allExpanded) {
      setOlderRevealed(false);
      setExpandedIds(new Set([newestMessage.id]));
    } else {
      setOlderRevealed(true);
      setExpandedIds(new Set(messages.map((m) => m.id)));
    }
  };

  const jumpToMessage = useCallback(
    (targetId: string): void => {
      if (messages.length > 1 && targetId !== messages[messages.length - 1]?.id) {
        setOlderRevealed(true);
      }
      setExpandedIds((prev) => {
        const next = new Set(prev);
        next.add(targetId);
        return next;
      });
      window.requestAnimationFrame(() => {
        const article = scrollRef.current?.querySelector<HTMLElement>(
          `[data-message-id="${CSS.escape(targetId)}"]`,
        );
        article?.scrollIntoView({ block: "nearest" });
        article?.querySelector<HTMLElement>("[data-testid='mail-letter-sender']")?.focus({
          preventScroll: true,
        });
      });
    },
    [messages],
  );

  const handleOpenFile = (file: MailboxFile): void => {
    if (file.source === "artifact") {
      setOpenArtifact({
        id: file.id,
        kind: "file",
        target: file.name || file.id,
        title: file.name || file.id,
      });
    } else {
      setOpenUpload({ id: file.id, name: file.name || file.id });
    }
  };

  const details = detailsOpen && recipient && (
    <MailDetails
      messages={messages}
      recipient={recipient}
      toggleRoom={paneToggleRoom}
      onOpenFile={handleOpenFile}
      onJumpToMessage={(id) => {
        // With no room for two columns, Details gives the pane back to the letter.
        if (!wideReader) setDetailsOverride(false);
        jumpToMessage(id);
      }}
      onClose={() => setDetailsOverride(false)}
    />
  );

  // Gmail's pair under the thread. Quote stands where Forward would.
  const replyAction = (
    <>
      <Button type="button" variant="outline" size="lg" onClick={onStartReply} data-testid="mail-reply-button">
        <ReplyIcon aria-hidden className="size-4" />
        <span>Reply</span>
      </Button>
      {newestMessage && onQuote ? (
        <Button type="button" variant="outline" size="lg" onClick={() => onQuote(newestMessage.body)}
          data-testid="mail-quote-button">
          <QuoteIcon aria-hidden className="size-4" />
          <span>Quote</span>
        </Button>
      ) : null}
    </>
  );

  const renderLetter = (message: InboxMessageView): ReactNode => {
    if (!recipient) return null;
    const isActionable = actionable?.id === message.id;
    const originQuestion =
      (message.inbox?.answers?.length ?? 0) > 0
        ? questionLetterFor(messages, message)
        : null;

    return (
      <MailLetter
        key={message.id}
        message={message}
        recipient={recipient}
        userLabel={userLabel}
        subject={conversation?.subject}
        expanded={expandedIds.has(message.id)}
        starred={starredIds.has(message.id)}
        actionableQuestion={isActionable}
        replying={replying}
        answeredQuestions={originQuestion?.inbox?.questions ?? []}
        picks={isActionable ? picks : {}}
        answerFiles={answerFiles}
        answerSending={answerSending}
        answerOutcome={isActionable ? answerOutcome : null}
        onToggleExpand={() => toggleMessage(message.id)}
        onToggleStar={() => toggleStar(message.id)}
        onStartReply={onStartReply}
        onQuote={onQuote}
        onChangePick={onChangePick}
        onSendAnswers={onSendAnswers}
        onReturnToAnswers={onCloseReply}
        onRevealAnswer={jumpToMessage}
        onOpenFile={handleOpenFile}
      />
    );
  };

  const labels = displayLabels(conversation?.labels);
  const highPriority = isHighPriority(conversation?.labels);
  const activeLabelSet = new Set(labels);
  const restoreLabel =
    (conversation?.incoming ?? 0) > 0 ? "Move to inbox" : "Restore to Sent";

  return (
    <section
      ref={readerRef}
      className="mail-reader flex min-h-0 min-w-0 flex-1 overflow-hidden"
      aria-label="Conversation"
      data-details={detailsOpen ? "true" : undefined}
      data-testid="mail-reader"
    >
      <div className="mail-reader-main">
      {/* Reader toolbar — responsive down to 320px */}
      <div
        className="workspace-header mail-toolbar flex shrink-0 items-center border-b border-border"
        data-testid="mail-reader-toolbar"
      >
        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip="Back to mail"
          className="shrink-0"
          onClick={onBack}
          data-testid="mail-back-button"
        >
          <ArrowLeftIcon className="size-4" />
        </TooltipIconButton>

        <Separator
          orientation="vertical"
          className="mail-toolbar-sep mx-1 data-[orientation=vertical]:h-4"
        />

        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip={conversation?.archived ? restoreLabel : "Archive"}
          disabled={!conversation}
          className="shrink-0"
          onClick={() => conversation && onArchive(!conversation.archived)}
          data-testid="mail-archive-button"
        >
          {conversation?.archived ? (
            <ArchiveRestoreIcon className="size-4" />
          ) : (
            <ArchiveIcon className="size-4" />
          )}
        </TooltipIconButton>

        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip="Mark unread"
          disabled={!conversation || conversation.incoming === 0}
          className="shrink-0"
          onClick={onMarkUnread}
          data-testid="mail-mark-unread-button"
        >
          <MailIcon className="size-4" />
        </TooltipIconButton>

        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip={conversation?.pinned ? "Unpin" : "Pin"}
          aria-pressed={conversation?.pinned ?? false}
          disabled={!conversation}
          className="shrink-0"
          onClick={onTogglePin}
          data-testid="mail-pin-button"
        >
          {conversation?.pinned ? (
            <PinOffIcon className="size-4" />
          ) : (
            <PinIcon className="size-4" />
          )}
        </TooltipIconButton>

        <LabelMenu
          availableLabels={availableLabels}
          activeLabels={activeLabelSet}
          highPriority={highPriority}
          onToggleLabel={onToggleLabel}
          onToggleHighPriority={onToggleHighPriority}
          open={labelMenuOpen}
          onOpenChange={onLabelMenuOpenChange}
          disabled={!conversation}
        />

        <div className="min-w-0 flex-1" />

        {workspaceId ? (
          <Button
            asChild
            variant="ghost"
            size="sm"
            className="mail-toolbar-session shrink-0 text-content-secondary"
            aria-label="Open session"
          >
            <Link href={`/w/${encodeURIComponent(workspaceId)}`}>
              <span>Session</span>
              <ArrowUpRightIcon aria-hidden className="size-3.5" />
            </Link>
          </Button>
        ) : null}

        {!detailsOpen && (
          <TooltipIconButton
            tooltip="Details"
            disabled={!recipient}
            className="shrink-0"
            onClick={() => setDetailsOverride(true)}
            data-testid="mail-details-toggle"
          >
            <InfoIcon className="size-4" />
          </TooltipIconButton>
        )}

        {position !== null && total > 0 ? (
          <span className="mail-toolbar-pos shrink-0 px-1.5 text-xs text-content-tertiary tabular-nums">
            {position} of {total}
          </span>
        ) : null}

        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip="Newer conversation"
          disabled={!canPrev}
          className="mail-page-nav shrink-0"
          onClick={onPrev}
        >
          <ChevronLeftIcon className="size-4" />
        </TooltipIconButton>
        <TooltipIconButton
          type="button"
          variant="ghost"
          size="icon"
          tooltip="Older conversation"
          disabled={!canNext}
          className="mail-page-nav shrink-0"
          onClick={onNext}
        >
          <ChevronRightIcon className="size-4" />
        </TooltipIconButton>
        {paneToggleRoom && !detailsOpen && <PaneToggleSlot />}
      </div>

        <div
          ref={scrollRef}
          className="mail-reader-scroller light-sheet"
          data-testid="mail-reader-scroller"
        >
          {loading && !thread ? (
            <div className="mail-reader-stack flex flex-col gap-4">
              <Skeleton className="h-6 w-2/3" />
              <div className="flex items-start gap-3">
                <Skeleton className="mail-skeleton-circle size-8 shrink-0" />
                <div className="flex flex-1 flex-col gap-2">
                  <Skeleton className="h-4 w-40" />
                  <Skeleton className="h-4 w-full" />
                  <Skeleton className="h-4 w-5/6" />
                </div>
              </div>
            </div>
          ) : error ? (
            <div className="mail-reader-stack">
              <ErrorState
                title="Could not load conversation"
                detail={error.message}
                retrying={retrying}
                onRetry={onRetry}
              />
            </div>
          ) : conversation && recipient ? (
            <div className="mail-reader-stack">
              {/* Subject header aligned to the shared letter edge */}
              <div className="mail-reader-subject">
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                  <h1 className="min-w-0 break-words text-xl font-semibold text-content-primary">
                    {conversation.subject}
                  </h1>
                  {highPriority && (
                    <span className="mail-tag text-xs">
                      <FlagIcon aria-hidden className="size-3" />
                      High priority
                    </span>
                  )}
                  {labels.map((label) => <MailLabel key={label} label={label} />)}
                </div>

                {messages.length > 1 ? (
                  <TooltipIconButton
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    tooltip={allExpanded ? "Collapse all" : "Expand all"}
                    className="shrink-0"
                    onClick={toggleExpandAll}
                  >
                    {allExpanded ? (
                      <ChevronsDownUpIcon className="size-4" />
                    ) : (
                      <ChevronsUpDownIcon className="size-4" />
                    )}
                  </TooltipIconButton>
                ) : null}
              </div>

              {/* Oldest first: letter rows, the count that folds a long thread, then the newest. */}
              <div className="flex flex-col">
                {(folds ? olderMessages.slice(0, 1) : olderMessages).map((msg) => renderLetter(msg))}
                {folds ? (
                  <div className="mail-older-band" data-testid="mail-older-band">
                    <button
                      type="button"
                      onClick={() => setOlderRevealed(true)}
                      className="mail-older-toggle text-sm focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-ring"
                      data-testid="mail-older-toggle"
                    >
                      <span className="mail-older-count text-xs tabular-nums">{hiddenOlder.length}</span>
                      <span>older messages</span>
                    </button>
                    {decisionHidden && actionable ? (
                      <button
                        type="button"
                        onClick={() => jumpToMessage(actionable.id)}
                        className="mail-decision-tag text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                        data-testid="mail-decision-jump"
                      >
                        <span>Decision waiting</span>
                        <ArrowUpRightIcon aria-hidden className="size-3.5" />
                      </button>
                    ) : null}
                  </div>
                ) : null}
                {folds ? renderLetter(olderMessages.at(-1)!) : null}
                {newestMessage ? renderLetter(newestMessage) : null}
              </div>

              {/* It stays at the foot of the pane while the thread is longer than the pane. */}
              {!replying && newestMessage ? (
                <div className="mail-reply-bar" data-testid="mail-reply-bar">{replyAction}</div>
              ) : null}

              {replying && (
                <ReplyEditor
                  recipient={recipient}
                  userLabel={userLabel}
                  body={replyBody}
                  bodyLimitBytes={bodyLimitBytes}
                  files={replyFiles}
                  sending={replySending}
                  outcome={replyOutcome}
                  onChangeBody={onChangeReplyBody}
                  onSend={onSendReply}
                  onClose={onCloseReply}
                  onDiscard={onDiscardReply}
                />
              )}
            </div>
          ) : null}
        </div>
      </div>

      {details}

      {workspaceId ? (
        <>
          <ArtifactViewer
            workspaceId={workspaceId}
            artifact={openArtifact}
            detail={openArtifact?.target ?? ""}
            onClose={() => setOpenArtifact(null)}
          />
          <AttachmentViewer
            workspaceId={workspaceId}
            attachment={openUpload}
            onClose={() => setOpenUpload(null)}
          />
        </>
      ) : null}
    </section>
  );
}
