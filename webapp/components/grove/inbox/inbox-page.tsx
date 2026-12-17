"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useDefaultLayout, type LayoutStorage } from "react-resizable-panels";
import { toast } from "sonner";

import { PaneToggleSlot, ShellPaneToggle } from "@/components/grove/shell/pane-toggle";
import { ShellHeader } from "@/components/grove/shell/shell-header";
import { shellTransition } from "@/components/grove/shell/shell-motion";
import { useSidebarUi } from "@/components/grove/shell/sidebar-state";
import { SplitHandle } from "@/components/grove/split-handle";
import { useMinWidth } from "@/components/grove/workspace/use-min-width";
import { ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable";
import {
  buildAnswerItems,
  buildMailRecipients,
  conversationBelongsInDrafts,
  DEFAULT_BODY_LIMIT_BYTES,
  displayLabels,
  isQuestionStaleError,
  lastDisplayedMessageId,
  mailboxAddressKey,
  openQuestionMessage,
  parseMailView,
  PRIORITY_HIGH_LABEL,
  receiptMessage,
  recipientForConversation,
  sameMailboxAddress,
  sortConversations,
  STALE_QUESTION_MESSAGE,
  type MailRecipient,
  type MailView,
  type QuestionPick,
  type SendOutcomeMessage,
  type ServerMailView,
} from "@/lib/grove/adapters/inbox";
import type {
  InboxConversationView,
  InboxQuery,
  MailboxAddress,
  MailboxFile,
} from "@/lib/grove/api";
import {
  useActivityStream,
  useComposeInbox,
  useInboxList,
  useInboxThread,
  useInboxUnread,
  useMailboxContacts,
  useMe,
  useModifyInbox,
  useReplyInbox,
} from "@/lib/grove/hooks";
import {
  clearComposeDraft,
  clearThreadDraft,
  EMPTY_COMPOSE_DRAFT,
  EMPTY_THREAD_DRAFT,
  hasComposeDraft,
  hasThreadDraft,
  listThreadDrafts,
  readComposeDraft,
  readThreadDraft,
  writeComposeDraft,
  writeThreadDraft,
  type ComposeMailDraft,
  type ThreadMailDraft,
} from "@/lib/grove/runtime/mail-draft";
import { ComposeWindow, type ComposeWindowMode } from "./compose-window";
import { ComposeButton, MailIndex, type MailIndexFilters } from "./mail-index";
import { MailReader } from "./mail-reader";
import { useMailFiles } from "./use-mail-files";
import { useMailShortcuts } from "./use-mail-shortcuts";

const SPLIT_MIN_WIDTH = 1080;
const SPLIT_STORAGE_ID = "grove-inbox-split-v1";
const SPLIT_PANELS = ["inbox-list", "inbox-reader"];

const SPLIT_STORAGE: LayoutStorage = {
  getItem: (key) => (typeof window === "undefined" ? null : window.localStorage.getItem(key)),
  setItem: (key, value) => {
    if (typeof window !== "undefined") window.localStorage.setItem(key, value);
  },
};

const EMPTY_FILTERS: MailIndexFilters = {
  query: "",
  unreadOnly: false,
  withFiles: false,
  workspace: null,
  label: null,
};

function inboxHref(view: MailView, threadId: string | null): string {
  const params = new URLSearchParams();
  if (view !== "inbox") params.set("view", view);
  if (threadId) params.set("c", threadId);
  const qs = params.toString();
  return qs ? `/inbox?${qs}` : "/inbox";
}

/**
 * Top-level state owner for the Grove Inbox page.
 *
 * Syncs open conversation (`?c=`) and view (`?view=`) with the URL, owns local
 * sessionStorage drafts, enforces first-deliberate-open rail collapse, and
 * coordinates the index, reader, Compose window, and keyboard shortcuts.
 *
 * Returns:
 *   Full Inbox workspace surface.
 */
export function InboxPage(): ReactNode {
  const router = useRouter();
  const searchParams = useSearchParams();

  const view = parseMailView(searchParams.get("view"));
  const openThreadId = searchParams.get("c") || null;

  const [filters, setFilters] = useState<MailIndexFilters>(EMPTY_FILTERS);
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [readerHidden, setReaderHidden] = useState(false);
  const [composeMode, setComposeMode] = useState<ComposeWindowMode>("closed");
  const [replying, setReplying] = useState(false);
  const [bulkLabelOpen, setBulkLabelOpen] = useState(false);
  const [readerLabelOpen, setReaderLabelOpen] = useState(false);

  // One visit-scoped flag for collapsing the expanded rail on first deliberate reader open.
  const firstDeliberateOpenRef = useRef(true);
  const prevRailCollapsedRef = useRef<boolean>(useSidebarUi.getState().collapsed);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const lastMarkedReadRef = useRef<string | null>(null);

  const desktop = useMinWidth(SPLIT_MIN_WIDTH);
  const panesRef = useRef<HTMLDivElement>(null);
  const [layout, setLayout] = useState<"solo" | "single" | "split">("single");
  const composing = composeMode === "open" || composeMode === "expanded";
  const wideEnoughToSplit = layout === "split";
  // Measure what the app rail leaves. Zero means Compose has taken a narrow page.
  useEffect(() => {
    const panes = panesRef.current;
    if (!panes) return;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry) return;
      const { width } = entry.contentRect;
      setLayout(width === 0 ? "solo" : width >= 910 ? "split" : "single");
    });
    observer.observe(panes);
    return () => observer.disconnect();
  }, []);
  const splitLayout = useDefaultLayout({
    id: SPLIT_STORAGE_ID,
    panelIds: SPLIT_PANELS,
    storage: SPLIT_STORAGE,
    onlySaveAfterUserInteractions: true,
  });

  // Track explicit manual rail reopen so later reader opens leave the rail open.
  useEffect(() => {
    return useSidebarUi.subscribe((state) => {
      const wasCollapsed = prevRailCollapsedRef.current;
      prevRailCollapsedRef.current = state.collapsed;
      if (wasCollapsed && !state.collapsed && !state.peek) {
        firstDeliberateOpenRef.current = false;
      }
    });
  }, []);

  const meQuery = useMe();
  const userSubject = meQuery.data?.subject ?? "local";
  const userLabel = meQuery.data?.email || "Me";

  const { snapshot } = useActivityStream();
  const contactsQuery = useMailboxContacts();
  const bodyLimitBytes = contactsQuery.data?.body_limit_bytes ?? DEFAULT_BODY_LIMIT_BYTES;

  const recipients = useMemo(
    () => buildMailRecipients(contactsQuery.data?.contacts, snapshot),
    [contactsQuery.data?.contacts, snapshot],
  );

  // Server query for list data. Drafts is local over the "all" server list.
  const serverView: ServerMailView = view === "drafts" ? "all" : view;
  const listQueryInput = useMemo<InboxQuery>(
    () => ({
      view: serverView,
      ...(filters.query.trim() ? { q: filters.query.trim() } : {}),
      ...(filters.unreadOnly && view !== "drafts" ? { unread: true } : {}),
      ...(filters.withFiles ? { files: true } : {}),
      ...(filters.workspace ? { workspace: filters.workspace } : {}),
      ...(filters.label ? { label: filters.label } : {}),
    }),
    [serverView, view, filters],
  );

  const inboxList = useInboxList(listQueryInput);
  const inboxUnread = useInboxUnread();
  const threadQuery = useInboxThread(openThreadId);
  const modifyInbox = useModifyInbox();
  const replyInbox = useReplyInbox();
  const composeInbox = useComposeInbox();

  // Local drafts state synchronized with sessionStorage.
  const [threadDrafts, setThreadDrafts] = useState<Map<string, ThreadMailDraft>>(() => new Map());
  const [activeDraft, setActiveDraft] = useState<ThreadMailDraft>(EMPTY_THREAD_DRAFT);
  const [composeDraft, setComposeDraft] = useState<ComposeMailDraft>(EMPTY_COMPOSE_DRAFT);

  const [replyOutcome, setReplyOutcome] = useState<SendOutcomeMessage | null>(null);
  const [answerOutcome, setAnswerOutcome] = useState<SendOutcomeMessage | null>(null);
  const [composeOutcome, setComposeOutcome] = useState<SendOutcomeMessage | null>(null);

  // File staging controllers for the three editors (one shared hook).
  const activeDraftRef = useRef(activeDraft);
  activeDraftRef.current = activeDraft;
  const openThreadRef = useRef(openThreadId);
  openThreadRef.current = openThreadId;
  const composeDraftRef = useRef(composeDraft);
  composeDraftRef.current = composeDraft;

  const persistActiveDraft = useCallback(
    (threadId: string | null, next: ThreadMailDraft) => {
      if (!threadId) return;
      writeThreadDraft(userSubject, threadId, next);
      setThreadDrafts((prev) => {
        const copy = new Map(prev);
        if (hasThreadDraft(next)) copy.set(threadId, next);
        else copy.delete(threadId);
        return copy;
      });
    },
    [userSubject],
  );

  const persistComposeDraft = useCallback(
    (next: ComposeMailDraft) => {
      writeComposeDraft(userSubject, next);
    },
    [userSubject],
  );

  const replyFiles = useMailFiles((reminders) => {
    const next: ThreadMailDraft = { ...activeDraftRef.current, replyFiles: reminders };
    setActiveDraft(next);
    persistActiveDraft(openThreadRef.current, next);
  });

  const answerFiles = useMailFiles((reminders) => {
    const next: ThreadMailDraft = { ...activeDraftRef.current, answerFiles: reminders };
    setActiveDraft(next);
    persistActiveDraft(openThreadRef.current, next);
  });

  const composeFiles = useMailFiles((reminders) => {
    const next: ComposeMailDraft = { ...composeDraftRef.current, files: reminders };
    setComposeDraft(next);
    persistComposeDraft(next);
  });

  // Restore draft index and Compose draft on mount or user change.
  const restoreComposeFilesRef = useRef(composeFiles.restoreReminders);
  restoreComposeFilesRef.current = composeFiles.restoreReminders;
  useEffect(() => {
    setThreadDrafts(listThreadDrafts(userSubject));
    const savedCompose = readComposeDraft(userSubject);
    if (savedCompose) {
      setComposeDraft(savedCompose);
      restoreComposeFilesRef.current(savedCompose.files);
    } else {
      setComposeDraft(EMPTY_COMPOSE_DRAFT);
      restoreComposeFilesRef.current([]);
    }
  }, [userSubject]);

  // Restore per-thread draft whenever the open conversation changes.
  const restoreReplyFilesRef = useRef(replyFiles.restoreReminders);
  restoreReplyFilesRef.current = replyFiles.restoreReminders;
  const restoreAnswerFilesRef = useRef(answerFiles.restoreReminders);
  restoreAnswerFilesRef.current = answerFiles.restoreReminders;
  useEffect(() => {
    setReplyOutcome(null);
    setAnswerOutcome(null);
    setReaderLabelOpen(false);
    if (!openThreadId) {
      setActiveDraft(EMPTY_THREAD_DRAFT);
      setReplying(false);
      restoreReplyFilesRef.current([]);
      restoreAnswerFilesRef.current([]);
      return;
    }
    const saved = readThreadDraft(userSubject, openThreadId) ?? EMPTY_THREAD_DRAFT;
    setActiveDraft(saved);
    restoreReplyFilesRef.current(saved.replyFiles);
    restoreAnswerFilesRef.current(saved.answerFiles);
    setReplying(saved.replyText.trim().length > 0 || saved.replyFiles.length > 0);
  }, [openThreadId, userSubject]);

  // Mark thread read through the last displayed letter after the thread loads.
  useEffect(() => {
    const thread = threadQuery.data;
    if (readerHidden || layout === "solo" || !thread || thread.conversation.thread_id !== openThreadId) return;
    const messages = thread.messages ?? [];
    const lastId = lastDisplayedMessageId(messages);
    if (!lastId) return;
    const hasUnread =
      thread.conversation.unread > 0 ||
      messages.some((msg) => msg.direction === "in" && !msg.read_at);
    if (!hasUnread) return;
    const stamp = `${thread.conversation.thread_id}:${lastId}`;
    if (lastMarkedReadRef.current === stamp) return;
    lastMarkedReadRef.current = stamp;
    modifyInbox.mutate({
      thread_ids: [thread.conversation.thread_id],
      read: true,
      read_through: lastId,
    });
  }, [threadQuery.data, openThreadId, readerHidden, layout, modifyInbox]);

  // Mail may store an artifact's display title. The snapshot already holds its
  // filename, needed both for the type icon and for choosing the file viewer.
  const resolveFiles = useMemo(() => {
    const names = new Map<string, string>();
    for (const project of snapshot?.projects ?? []) {
      for (const { state } of project.workspaces) {
        for (const ref of state.artifact_refs ?? []) {
          if (ref.kind === "file") names.set(`${state.id}/${ref.id}`, ref.target.split("/").pop()!);
        }
      }
    }
    return (workspace: string, files?: MailboxFile[]) => files?.map((file) => {
      const name = file.source === "artifact" && !file.url && names.get(`${workspace}/${file.id}`);
      return name ? { ...file, name } : file;
    });
  }, [snapshot]);

  const readerThread = useMemo(() => {
    const thread = threadQuery.data;
    if (!thread) return undefined;
    const workspace = thread.conversation.workspace.workspace_id;
    return { ...thread, messages: thread.messages?.map((message) => ({
      ...message, files: resolveFiles(workspace, message.files),
    })) };
  }, [threadQuery.data, resolveFiles]);

  const rawConversations = useMemo(() => {
    const pages = inboxList.data?.pages ?? [];
    const seen = new Set<string>();
    const merged: InboxConversationView[] = [];
    for (const page of pages) {
      for (const conv of page.conversations ?? []) {
        if (seen.has(conv.thread_id)) continue;
        seen.add(conv.thread_id);
        merged.push(conv.files ? { ...conv,
          file_previews: resolveFiles(conv.workspace.workspace_id, conv.file_previews),
        } : conv);
      }
    }
    return merged;
  }, [inboxList.data?.pages, resolveFiles]);

  const visibleConversations = useMemo(() => {
    const filtered = rawConversations.filter((conv) => {
      if (view === "drafts") {
        return conversationBelongsInDrafts(conv, threadDrafts.has(conv.thread_id));
      }
      if (view !== "all" && conv.archived) return false;
      if (view === "inbox" && conv.incoming === 0) return false;
      if (view === "sent" && conv.messages <= conv.incoming) return false;
      if (filters.unreadOnly && conv.unread === 0 && conv.thread_id !== openThreadId) {
        return false;
      }
      return true;
    });
    return sortConversations(filtered);
  }, [rawConversations, view, threadDrafts, filters.unreadOnly, openThreadId]);

  const availableLabels = useMemo(() => {
    const set = new Set<string>();
    for (const conv of rawConversations) {
      for (const label of displayLabels(conv.labels)) set.add(label);
    }
    if (threadQuery.data) {
      for (const label of displayLabels(threadQuery.data.conversation.labels)) set.add(label);
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [rawConversations, threadQuery.data]);

  const resolveRecipient = useCallback(
    (conv: InboxConversationView): MailRecipient =>
      recipientForConversation(conv, recipients, snapshot),
    [recipients, snapshot],
  );

  const openRecipient = useMemo(() => {
    if (!threadQuery.data) return null;
    return resolveRecipient(threadQuery.data.conversation);
  }, [threadQuery.data, resolveRecipient]);

  // URL navigation helpers.
  const replaceUrl = useCallback(
    (nextView: MailView, nextThreadId: string | null) => {
      router.replace(inboxHref(nextView, nextThreadId), { scroll: false });
    },
    [router],
  );

  const openConversation = useCallback(
    (threadId: string, deliberate = true) => {
      const movingFromListOnly = openThreadId === null || readerHidden;
      const shouldCollapseRail =
        deliberate &&
        movingFromListOnly &&
        desktop &&
        firstDeliberateOpenRef.current;

      if (shouldCollapseRail) {
        firstDeliberateOpenRef.current = false;
        const rail = useSidebarUi.getState();
        shellTransition(() => {
          if (!rail.collapsed) rail.setCollapsed(true);
          setReaderHidden(false);
          replaceUrl(view, threadId);
        });
        return;
      }

      setReaderHidden(false);
      replaceUrl(view, threadId);
    },
    [openThreadId, readerHidden, desktop, view, replaceUrl],
  );

  const closeConversation = useCallback(() => {
    const previous = openThreadId;
    setReaderHidden(false);
    setReplying(false);
    replaceUrl(view, null);
    if (previous) {
      window.requestAnimationFrame(() => {
        document
          .querySelector<HTMLAnchorElement>(`[data-row="${CSS.escape(previous)}"] a`)
          ?.focus();
      });
    }
  }, [openThreadId, view, replaceUrl]);

  const toggleReaderPane = useCallback(() => {
    if (!openThreadId || !wideEnoughToSplit) return;
    if (!readerHidden) {
      shellTransition(() => setReaderHidden(true));
      return;
    }
    if (firstDeliberateOpenRef.current) {
      firstDeliberateOpenRef.current = false;
      const rail = useSidebarUi.getState();
      shellTransition(() => {
        if (!rail.collapsed) rail.setCollapsed(true);
        setReaderHidden(false);
      });
      return;
    }
    shellTransition(() => setReaderHidden(false));
  }, [openThreadId, wideEnoughToSplit, readerHidden]);

  const handleViewChange = useCallback(
    (nextView: MailView) => {
      if (nextView === view) return;
      setSelectedIds(new Set());
      setReaderHidden(false);
      setReplying(false);
      replaceUrl(nextView, null);
    },
    [view, replaceUrl],
  );

  const handleFiltersChange = useCallback((next: MailIndexFilters) => {
    setSelectedIds(new Set());
    setFilters(next);
  }, []);

  const handleClearFilters = useCallback(() => {
    setSelectedIds(new Set());
    setFilters(EMPTY_FILTERS);
  }, []);

  // Selection helpers.
  const toggleCheck = useCallback((threadId: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(threadId)) next.delete(threadId);
      else next.add(threadId);
      return next;
    });
  }, []);

  const toggleSelectAll = useCallback(() => {
    const ids = visibleConversations.map((c) => c.thread_id);
    setSelectedIds((prev) => {
      const all = ids.length > 0 && ids.every((id) => prev.has(id));
      return all ? new Set() : new Set(ids);
    });
  }, [visibleConversations]);

  // Triage mutations with Undo and failure reporting.
  const runArchive = useCallback(
    (ids: string[], archived: boolean) => {
      if (ids.length === 0) return;
      const targetIds = ids.filter((id) => {
        const row =
          rawConversations.find((c) => c.thread_id === id) ??
          (threadQuery.data?.conversation.thread_id === id
            ? threadQuery.data.conversation
            : undefined);
        return row ? row.archived !== archived : true;
      });
      if (targetIds.length === 0) return;

      const closingOpen = archived && openThreadId !== null && targetIds.includes(openThreadId);
      if (closingOpen) {
        setReaderHidden(false);
        setReplying(false);
        replaceUrl(view, null);
      }
      setSelectedIds(new Set());

      modifyInbox.mutate(
        { thread_ids: targetIds, archived },
        {
          onSuccess: () => {
            if (!archived) return;
            const label =
              targetIds.length === 1
                ? "Conversation archived"
                : `${targetIds.length} conversations archived`;
            toast(label, {
              action: {
                label: "Undo",
                onClick: () => {
                  modifyInbox.mutate(
                    { thread_ids: targetIds, archived: false },
                    {
                      onError: (err) => {
                        toast.error(err.message || "Could not restore conversation.");
                      },
                    },
                  );
                },
              },
            });
          },
          onError: (err) => {
            toast.error(
              err.message || (archived ? "Could not archive conversation." : "Could not restore conversation."),
            );
            if (closingOpen && openThreadId) {
              replaceUrl(view, openThreadId);
            }
          },
        },
      );
    },
    [rawConversations, threadQuery.data, openThreadId, view, replaceUrl, modifyInbox],
  );

  const runMarkRead = useCallback(
    (ids: string[], read: boolean) => {
      if (ids.length === 0) return;
      const closingOpen = !read && openThreadId !== null && ids.includes(openThreadId);
      if (closingOpen) {
        lastMarkedReadRef.current = null;
        setReaderHidden(false);
        setReplying(false);
        replaceUrl(view, null);
      }
      setSelectedIds(new Set());
      modifyInbox.mutate(
        { thread_ids: ids, read },
        {
          onError: (err) => {
            toast.error(err.message || "Could not update read state.");
          },
        },
      );
    },
    [openThreadId, view, replaceUrl, modifyInbox],
  );

  const runTogglePin = useCallback(
    (ids: string[]) => {
      if (ids.length === 0) return;
      const rows = ids
        .map(
          (id) =>
            rawConversations.find((c) => c.thread_id === id) ??
            (threadQuery.data?.conversation.thread_id === id
              ? threadQuery.data.conversation
              : undefined),
        )
        .filter((r): r is InboxConversationView => r !== undefined);
      const nextPinned = !rows.every((r) => r.pinned);
      modifyInbox.mutate(
        { thread_ids: ids, pinned: nextPinned },
        {
          onError: (err) => {
            toast.error(err.message || "Could not update pin.");
          },
        },
      );
    },
    [rawConversations, threadQuery.data, modifyInbox],
  );

  const runToggleLabel = useCallback(
    (ids: string[], label: string, checked: boolean) => {
      if (ids.length === 0) return;
      for (const id of ids) {
        const row =
          rawConversations.find((c) => c.thread_id === id) ??
          (threadQuery.data?.conversation.thread_id === id
            ? threadQuery.data.conversation
            : undefined);
        const existing = row?.labels ?? [];
        const nextLabels = checked
          ? Array.from(new Set([...existing, label]))
          : existing.filter((item) => item !== label);
        modifyInbox.mutate(
          { thread_ids: [id], labels: nextLabels },
          {
            onError: (err) => {
              toast.error(err.message || "Could not update labels.");
            },
          },
        );
      }
    },
    [rawConversations, threadQuery.data, modifyInbox],
  );

  // Draft editing handlers.
  const handleReplyBodyChange = useCallback(
    (text: string) => {
      setReplyOutcome(null);
      const next: ThreadMailDraft = { ...activeDraftRef.current, replyText: text };
      setActiveDraft(next);
      persistActiveDraft(openThreadId, next);
    },
    [openThreadId, persistActiveDraft],
  );

  const handleDiscardReply = useCallback(() => {
    setReplyOutcome(null);
    replyFiles.clear();
    const next: ThreadMailDraft = {
      ...activeDraftRef.current,
      replyText: "",
      replyFiles: [],
    };
    setActiveDraft(next);
    persistActiveDraft(openThreadId, next);
    setReplying(false);
  }, [openThreadId, persistActiveDraft, replyFiles]);

  const actionableQuestion = threadQuery.data
    ? openQuestionMessage(threadQuery.data.messages ?? [])
    : null;

  // Keep picks scoped to the current actionable question ID so old picks never apply to a newer question.
  const currentQuestionPicks = useMemo<Readonly<Record<string, QuestionPick>>>(() => {
    if (!actionableQuestion) return {};
    if (activeDraft.questionId && activeDraft.questionId !== actionableQuestion.id) {
      return {};
    }
    return activeDraft.picks;
  }, [actionableQuestion, activeDraft]);

  const handleChangePick = useCallback(
    (questionId: string, nextPick: QuestionPick) => {
      if (!actionableQuestion) return;
      setAnswerOutcome(null);
      const basePicks =
        activeDraftRef.current.questionId === actionableQuestion.id
          ? activeDraftRef.current.picks
          : {};
      const next: ThreadMailDraft = {
        ...activeDraftRef.current,
        questionId: actionableQuestion.id,
        picks: { ...basePicks, [questionId]: nextPick },
      };
      setActiveDraft(next);
      persistActiveDraft(openThreadId, next);
    },
    [actionableQuestion, openThreadId, persistActiveDraft],
  );

  // Shared upload-then-send handlers for Reply, Answer, and Compose.
  const handleSendReply = useCallback(async () => {
    if (!openThreadId || !threadQuery.data) return;
    const workspaceId = threadQuery.data.conversation.workspace.workspace_id;
    const body = activeDraftRef.current.replyText.trim();
    if (!body) return;
    setReplyOutcome(null);

    const upload = await replyFiles.uploadAll(workspaceId);
    if (!upload.ok) return;

    try {
      const receipt = await replyInbox.mutateAsync({
        threadId: openThreadId,
        reply: {
          body,
          ...(upload.attachmentIds.length > 0 ? { attachments: upload.attachmentIds } : {}),
        },
      });
      const outcome = receiptMessage(receipt, openRecipient?.title);
      if (outcome) {
        setReplyOutcome(outcome);
        return;
      }
      replyFiles.clear();
      const remaining: ThreadMailDraft = {
        ...activeDraftRef.current,
        replyText: "",
        replyFiles: [],
      };
      setActiveDraft(remaining);
      if (hasThreadDraft(remaining)) persistActiveDraft(openThreadId, remaining);
      else {
        clearThreadDraft(userSubject, openThreadId);
        setThreadDrafts((prev) => {
          const copy = new Map(prev);
          copy.delete(openThreadId);
          return copy;
        });
      }
      setReplying(false);
    } catch (caught) {
      setReplyOutcome({
        tone: "error",
        text: caught instanceof Error ? caught.message : "Could not send reply.",
      });
    }
  }, [
    openThreadId,
    threadQuery.data,
    replyFiles,
    replyInbox,
    openRecipient,
    persistActiveDraft,
    userSubject,
  ]);

  const handleSendAnswers = useCallback(async () => {
    if (!openThreadId || !threadQuery.data || !actionableQuestion) return;
    const workspaceId = threadQuery.data.conversation.workspace.workspace_id;
    const questions = actionableQuestion.inbox?.questions ?? [];
    const answers = buildAnswerItems(questions, currentQuestionPicks);
    setAnswerOutcome(null);

    const upload = await answerFiles.uploadAll(workspaceId);
    if (!upload.ok) return;

    try {
      const receipt = await replyInbox.mutateAsync({
        threadId: openThreadId,
        reply: {
          question_id: actionableQuestion.id,
          answers,
          ...(upload.attachmentIds.length > 0 ? { attachments: upload.attachmentIds } : {}),
        },
      });
      const outcome = receiptMessage(receipt, openRecipient?.title);
      if (outcome) {
        setAnswerOutcome(outcome);
        return;
      }
      answerFiles.clear();
      const remaining: ThreadMailDraft = {
        ...activeDraftRef.current,
        questionId: null,
        picks: {},
        answerFiles: [],
      };
      setActiveDraft(remaining);
      if (hasThreadDraft(remaining)) persistActiveDraft(openThreadId, remaining);
      else {
        clearThreadDraft(userSubject, openThreadId);
        setThreadDrafts((prev) => {
          const copy = new Map(prev);
          copy.delete(openThreadId);
          return copy;
        });
      }
    } catch (caught) {
      if (isQuestionStaleError(caught)) {
        setAnswerOutcome({ tone: "warning", text: STALE_QUESTION_MESSAGE });
        void threadQuery.refetch();
        return;
      }
      setAnswerOutcome({
        tone: "error",
        text: caught instanceof Error ? caught.message : "Could not send answers.",
      });
    }
  }, [
    openThreadId,
    threadQuery,
    actionableQuestion,
    currentQuestionPicks,
    answerFiles,
    replyInbox,
    openRecipient,
    persistActiveDraft,
    userSubject,
  ]);

  // Compose handlers.
  const handleSelectComposeRecipient = useCallback(
    (address: MailboxAddress) => {
      const changed = !sameMailboxAddress(composeDraftRef.current.recipient, address);
      const hadFiles = composeFiles.items.length > 0;
      if (changed && hadFiles) {
        composeFiles.clear();
        setComposeOutcome({
          tone: "warning",
          text: "Files removed because the recipient changed. Add them again for the new workspace.",
        });
      } else {
        setComposeOutcome(null);
      }
      const next: ComposeMailDraft = {
        ...composeDraftRef.current,
        recipient: address,
        files: changed && hadFiles ? [] : composeDraftRef.current.files,
      };
      setComposeDraft(next);
      persistComposeDraft(next);
    },
    [composeFiles, persistComposeDraft],
  );

  const handleClearComposeRecipient = useCallback(() => {
    const hadFiles = composeFiles.items.length > 0;
    if (hadFiles) {
      composeFiles.clear();
      setComposeOutcome({
        tone: "warning",
        text: "Files removed because the recipient changed. Add them again for the new workspace.",
      });
    } else {
      setComposeOutcome(null);
    }
    const next: ComposeMailDraft = {
      ...composeDraftRef.current,
      recipient: null,
      files: [],
    };
    setComposeDraft(next);
    persistComposeDraft(next);
  }, [composeFiles, persistComposeDraft]);

  const handleComposeSubjectChange = useCallback(
    (subject: string) => {
      setComposeOutcome(null);
      const next: ComposeMailDraft = { ...composeDraftRef.current, subject };
      setComposeDraft(next);
      persistComposeDraft(next);
    },
    [persistComposeDraft],
  );

  const handleComposeBodyChange = useCallback(
    (body: string) => {
      setComposeOutcome(null);
      const next: ComposeMailDraft = { ...composeDraftRef.current, body };
      setComposeDraft(next);
      persistComposeDraft(next);
    },
    [persistComposeDraft],
  );

  const handleDiscardCompose = useCallback(() => {
    composeFiles.clear();
    clearComposeDraft(userSubject);
    setComposeDraft(EMPTY_COMPOSE_DRAFT);
    setComposeOutcome(null);
    setComposeMode("closed");
  }, [composeFiles, userSubject]);

  const handleSendCompose = useCallback(async (openSession = false) => {
    const draft = composeDraftRef.current;
    if (!draft.recipient) return;
    const subject = draft.subject.trim();
    const body = draft.body.trim();
    if (!subject || !body) return;
    setComposeOutcome(null);

    const recipientKey = mailboxAddressKey(draft.recipient);
    const recipientInfo = recipients.find((r) => r.addressKey === recipientKey);

    const upload = await composeFiles.uploadAll(draft.recipient.workspace_id);
    if (!upload.ok) return;

    try {
      const receipt = await composeInbox.mutateAsync({
        recipient: draft.recipient,
        subject,
        body,
        ...(upload.attachmentIds.length > 0 ? { attachments: upload.attachmentIds } : {}),
      });
      const outcome = receiptMessage(receipt, recipientInfo?.title);
      if (outcome) {
        setComposeOutcome(outcome);
        return;
      }

      composeFiles.clear();
      clearComposeDraft(userSubject);
      setComposeDraft(EMPTY_COMPOSE_DRAFT);
      setComposeOutcome(null);
      setComposeMode("closed");

      if (openSession) router.push(`/w/${encodeURIComponent(draft.recipient.workspace_id)}`);
      const sentThreadId = receipt.message_id ?? null;
      toast("Message sent", {
        action: sentThreadId
          ? {
              label: "View message",
              onClick: () => {
                setFilters(EMPTY_FILTERS);
                setSelectedIds(new Set());
                setReaderHidden(false);
                replaceUrl("sent", sentThreadId);
              },
            }
          : undefined,
      });
    } catch (caught) {
      setComposeOutcome({
        tone: "error",
        text: caught instanceof Error ? caught.message : "Could not send message.",
      });
    }
  }, [recipients, composeFiles, composeInbox, userSubject, replaceUrl, router]);

  // Reader position & Prev/Next navigation.
  const openPositionIndex = openThreadId
    ? visibleConversations.findIndex((c) => c.thread_id === openThreadId)
    : -1;
  const prevThreadId =
    openPositionIndex > 0 ? visibleConversations[openPositionIndex - 1]!.thread_id : null;
  const nextThreadId =
    openPositionIndex >= 0 && openPositionIndex < visibleConversations.length - 1
      ? visibleConversations[openPositionIndex + 1]!.thread_id
      : null;

  // Keyboard shortcuts.
  const focusedThreadId = (): string | null => {
    if (typeof document === "undefined") return openThreadId;
    const row = document.activeElement?.closest<HTMLElement>("[data-row]");
    return row?.dataset.row ?? openThreadId;
  };

  const shortcutTargets = (): string[] => {
    if (selectedIds.size > 0) return Array.from(selectedIds);
    const target = focusedThreadId();
    return target ? [target] : [];
  };

  useMailShortcuts({
    enabled: true,
    hasOpenThread: openThreadId !== null && !readerHidden,
    hasSelection: selectedIds.size > 0,
    isComposeOpen: composing,
    isReplying: replying,
    onCompose: () => setComposeMode("open"),
    onFocusSearch: () => {
      if (selectedIds.size) setSelectedIds(new Set());
      window.requestAnimationFrame(() => searchInputRef.current?.focus());
    },
    onMoveFocus: (delta) => {
      if (visibleConversations.length === 0) return;
      const ids = visibleConversations.map((c) => c.thread_id);
      const current = focusedThreadId();
      const idx = current ? ids.indexOf(current) : -1;
      const nextIdx =
        idx < 0
          ? delta > 0
            ? 0
            : ids.length - 1
          : Math.max(0, Math.min(ids.length - 1, idx + delta));
      const nextId = ids[nextIdx];
      if (!nextId) return;
      document
        .querySelector<HTMLAnchorElement>(`[data-row="${CSS.escape(nextId)}"] a`)
        ?.focus();
    },
    onOpenFocused: () => {
      const target = focusedThreadId();
      if (target) openConversation(target, true);
    },
    onBack: closeConversation,
    onReply: () => setReplying(true),
    onArchive: () => runArchive(shortcutTargets(), true),
    onPin: () => runTogglePin(shortcutTargets()),
    onToggleSelect: () => {
      const target = focusedThreadId();
      if (target) toggleCheck(target);
    },
    onOpenLabels: () => {
      if (selectedIds.size > 0) setBulkLabelOpen(true);
      else if (openThreadId) setReaderLabelOpen(true);
    },
    onMarkUnread: () => {
      const targets = shortcutTargets().filter((id) => {
        const row = rawConversations.find((c) => c.thread_id === id);
        return row ? row.incoming > 0 : true;
      });
      runMarkRead(targets, false);
    },
    onMarkRead: () => runMarkRead(shortcutTargets(), true),
    onEscape: () => {
      if (composing) {
        setComposeMode("closed");
      } else if (replying) {
        setReplying(false);
      }
    },
  });

  // Draft count for the Drafts view tab.
  const draftCount = useMemo(() => {
    let count = hasComposeDraft(composeDraft) ? 1 : 0;
    for (const threadId of threadDrafts.keys()) {
      const row = rawConversations.find((c) => c.thread_id === threadId);
      if (!row || !row.archived) count += 1;
    }
    return count;
  }, [composeDraft, threadDrafts, rawConversations]);

  const showReader = openThreadId !== null && !readerHidden;
  const showSplit = wideEnoughToSplit && showReader;
  const showPaneToggle = wideEnoughToSplit && openThreadId !== null;
  const header = (
    <ShellHeader title="Inbox" actions={
      <div className="workspace-pane-actions flex items-center gap-2">
        <ComposeButton onClick={() => setComposeMode("open")} />
        {showPaneToggle && !showSplit && <PaneToggleSlot />}
      </div>
    } />
  );

  const indexNode = (
    <MailIndex
      view={view}
      filters={filters}
      conversations={visibleConversations}
      unreadCount={inboxUnread}
      draftCount={draftCount}
      onViewChange={handleViewChange}
      openThreadId={showReader ? openThreadId : null}
      selectedIds={selectedIds}
      availableLabels={availableLabels}
      recipients={recipients}
      resolveRecipient={resolveRecipient}
      threadDrafts={threadDrafts}
      composeDraft={composeDraft}
      loading={inboxList.isPending}
      error={inboxList.error}
      retrying={inboxList.isFetching}
      hasNextPage={Boolean(inboxList.hasNextPage)}
      fetchingNextPage={inboxList.isFetchingNextPage}
      searchInputRef={searchInputRef}
      labelMenuOpen={bulkLabelOpen}
      onLabelMenuOpenChange={setBulkLabelOpen}
      buildRowHref={(threadId) => inboxHref(view, threadId)}
      onFiltersChange={handleFiltersChange}
      onClearFilters={handleClearFilters}
      onCompose={() => setComposeMode("open")}
      onOpenConversation={(id) => openConversation(id, true)}
      onToggleCheck={toggleCheck}
      onToggleSelectAll={toggleSelectAll}
      onBulkArchive={(archived) => runArchive(Array.from(selectedIds), archived)}
      onBulkMarkRead={() => runMarkRead(Array.from(selectedIds), true)}
      onBulkMarkUnread={() => runMarkRead(Array.from(selectedIds), false)}
      onBulkPin={() => runTogglePin(Array.from(selectedIds))}
      onBulkToggleLabel={(label, checked) =>
        runToggleLabel(Array.from(selectedIds), label, checked)
      }
      onBulkToggleHighPriority={(checked) =>
        runToggleLabel(Array.from(selectedIds), PRIORITY_HIGH_LABEL, checked)
      }
      onLoadMore={() => void inboxList.fetchNextPage()}
      onRetry={() => void inboxList.refetch()}
    />
  );

  const readerNode = openThreadId ? (
    <MailReader
      thread={readerThread}
      userSubject={userSubject}
      onQuote={(body) => {
        handleReplyBodyChange(`${activeDraft.replyText}\n\n${body.replace(/^/gm, "> ")}`);
        setReplying(true);
      }}
      recipient={openRecipient}
      userLabel={userLabel}
      loading={threadQuery.isPending}
      error={threadQuery.error}
      retrying={threadQuery.isFetching}
      position={openPositionIndex >= 0 ? openPositionIndex + 1 : null}
      total={visibleConversations.length}
      canPrev={prevThreadId !== null}
      canNext={nextThreadId !== null}
      availableLabels={availableLabels}
      labelMenuOpen={readerLabelOpen}
      replying={replying}
      replyBody={activeDraft.replyText}
      bodyLimitBytes={bodyLimitBytes}
      replyFiles={replyFiles}
      replySending={replyFiles.uploading || replyInbox.isPending}
      replyOutcome={replyOutcome}
      picks={currentQuestionPicks}
      answerFiles={answerFiles}
      answerSending={answerFiles.uploading || replyInbox.isPending}
      answerOutcome={answerOutcome}
      paneToggleRoom={showPaneToggle && showSplit}
      onBack={closeConversation}
      onArchive={(archived) => runArchive([openThreadId], archived)}
      onMarkUnread={() => runMarkRead([openThreadId], false)}
      onTogglePin={() => runTogglePin([openThreadId])}
      onToggleLabel={(label, checked) => runToggleLabel([openThreadId], label, checked)}
      onToggleHighPriority={(checked) =>
        runToggleLabel([openThreadId], PRIORITY_HIGH_LABEL, checked)
      }
      onLabelMenuOpenChange={setReaderLabelOpen}
      onPrev={() => prevThreadId && openConversation(prevThreadId, false)}
      onNext={() => nextThreadId && openConversation(nextThreadId, false)}
      onStartReply={() => setReplying(true)}
      onCloseReply={() => setReplying(false)}
      onChangeReplyBody={handleReplyBodyChange}
      onSendReply={() => void handleSendReply()}
      onDiscardReply={handleDiscardReply}
      onChangePick={handleChangePick}
      onSendAnswers={() => void handleSendAnswers()}
      onRetry={() => void threadQuery.refetch()}
    />
  ) : null;

  const mainPanel = (
    <div className="shell-panel flex h-full min-h-0 min-w-0 flex-col" data-shell-pane="main">
      {header}
      {showReader && !showSplit ? readerNode : indexNode}
    </div>
  );

  return (
    <div className="mail-surface relative flex min-h-0 min-w-0 flex-1" data-testid="inbox-page"
      data-compose={composeMode}>
      {showPaneToggle && (
        <ShellPaneToggle inset pressed={showSplit} onClick={toggleReaderPane}
          label={showSplit ? "Hide conversation" : "Show conversation"} testId="inbox-pane-toggle" />
      )}
      <div ref={panesRef} className="mail-main flex min-h-0 min-w-0 flex-1 flex-col">
        {showSplit ? (
          <ResizablePanelGroup
            id={SPLIT_STORAGE_ID}
            orientation="horizontal"
            defaultLayout={splitLayout.defaultLayout}
            onLayoutChanged={splitLayout.onLayoutChanged}
            className="min-h-0 flex-1"
          >
            <ResizablePanel id={SPLIT_PANELS[0]} defaultSize="35%" minSize="380px" maxSize="46%">
              {mainPanel}
            </ResizablePanel>
            <SplitHandle />
            <ResizablePanel id={SPLIT_PANELS[1]} minSize="460px">
              <div className="shell-panel flex h-full min-h-0 min-w-0 flex-col" data-shell-pane="side">
                {readerNode}
              </div>
            </ResizablePanel>
          </ResizablePanelGroup>
        ) : mainPanel}
      </div>

      <ComposeWindow
        mode={composeMode}
        solo={layout === "solo"}
        draft={composeDraft}
        recipients={recipients}
        bodyLimitBytes={bodyLimitBytes}
        files={composeFiles}
        sending={composeFiles.uploading || composeInbox.isPending}
        outcome={composeOutcome}
        onModeChange={setComposeMode}
        onSelectRecipient={handleSelectComposeRecipient}
        onClearRecipient={handleClearComposeRecipient}
        onChangeSubject={handleComposeSubjectChange}
        onChangeBody={handleComposeBodyChange}
        onSend={(openSession) => void handleSendCompose(openSession)}
        onDiscard={handleDiscardCompose}
      />
    </div>
  );
}
