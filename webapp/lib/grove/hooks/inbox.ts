"use client";

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
  type QueryKey,
  type UseInfiniteQueryResult,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query";

import type {
  InboxComposeRequest,
  InboxConversationView,
  InboxListView,
  InboxModifyRequest,
  InboxQuery,
  InboxReplyRequest,
  InboxThreadView,
  InboxUnreadView,
  MailboxReceipt,
} from "@/lib/grove/api";
import { groveClient } from "./client";
import { groveKeys } from "./keys";

const INBOX_LIST_PREFIX = ["grove", "inbox", "list"] as const;
const UNREAD_COUNT_QUERY: InboxQuery = { view: "inbox", unread: true };
const DELIVERED_STAGE: MailboxReceipt["stage"] = "delivered";

/** Cached inbox entries captured before an optimistic mutation so errors can roll back cleanly. */
export interface InboxCacheSnapshot {
  readonly lists: ReadonlyArray<readonly [QueryKey, InfiniteData<InboxListView> | undefined]>;
  readonly threads: ReadonlyArray<readonly [QueryKey, InboxThreadView | undefined]>;
}

/**
 * Apply an inbox modification to one conversation row without touching unrelated fields.
 *
 * @param row Existing conversation summary from a list page or thread cache.
 * @param change Requested state changes and target thread ids.
 * @returns The updated row, or the same reference when nothing changed.
 */
export function patchInboxConversation(
  row: InboxConversationView,
  change: InboxModifyRequest,
): InboxConversationView {
  if (!change.thread_ids.includes(row.thread_id)) return row;
  const pinned = change.pinned ?? row.pinned;
  const archived = change.archived ?? row.archived;
  const labels = change.labels != null ? [...change.labels] : row.labels;
  let unread = row.unread;
  if (change.read === true) {
    unread = 0;
  } else if (change.read === false && row.incoming > 0) {
    unread = Math.max(row.unread, 1);
  }
  if (
    pinned === row.pinned &&
    archived === row.archived &&
    labels === row.labels &&
    unread === row.unread
  ) {
    return row;
  }
  return { ...row, pinned, archived, labels, unread };
}

/**
 * Patch every matching conversation across all pages of an infinite inbox list.
 *
 * Archiving flips `archived` in place without removing the row; invalidation on
 * settle reconciles view membership against the daemon.
 *
 * @param data Cached infinite list pages.
 * @param change Requested state changes and target thread ids.
 * @returns Updated infinite data, or the same reference when no row changed.
 */
export function patchInboxList(
  data: InfiniteData<InboxListView>,
  change: InboxModifyRequest,
): InfiniteData<InboxListView> {
  const ids = new Set(change.thread_ids);
  let listChanged = false;
  const pages = data.pages.map((page) => {
    if (!page.conversations?.length) return page;
    let pageChanged = false;
    const conversations = page.conversations.map((row) => {
      if (!ids.has(row.thread_id)) return row;
      const next = patchInboxConversation(row, change);
      if (next !== row) pageChanged = true;
      return next;
    });
    if (!pageChanged) return page;
    listChanged = true;
    return { ...page, conversations };
  });
  return listChanged ? { ...data, pages } : data;
}

/**
 * Patch a cached thread's conversation summary while leaving its letters untouched.
 *
 * @param thread Cached thread view.
 * @param change Requested state changes and target thread ids.
 * @returns Updated thread view, or the same reference when nothing changed.
 */
export function patchInboxThread(
  thread: InboxThreadView,
  change: InboxModifyRequest,
): InboxThreadView {
  const conversation = patchInboxConversation(thread.conversation, change);
  return conversation === thread.conversation ? thread : { ...thread, conversation };
}

/**
 * Snapshot affected inbox cache entries and apply `change` optimistically.
 *
 * @param queryClient Active react-query client.
 * @param change Requested state changes and target thread ids.
 * @returns Snapshot of the previous list and thread entries for rollback.
 */
export function applyInboxModify(
  queryClient: QueryClient,
  change: InboxModifyRequest,
): InboxCacheSnapshot {
  const lists = queryClient.getQueriesData<InfiniteData<InboxListView>>({
    queryKey: INBOX_LIST_PREFIX,
  });
  for (const [key, data] of lists) {
    if (!data) continue;
    const patched = patchInboxList(data, change);
    if (patched !== data) queryClient.setQueryData(key, patched);
  }

  const threads: Array<readonly [QueryKey, InboxThreadView | undefined]> = [];
  for (const threadId of change.thread_ids) {
    const key = groveKeys.inboxThread(threadId);
    const existing = queryClient.getQueryData<InboxThreadView>(key);
    if (existing === undefined) continue;
    threads.push([key, existing]);
    const patched = patchInboxThread(existing, change);
    if (patched !== existing) queryClient.setQueryData(key, patched);
  }

  return { lists, threads };
}

/**
 * Restore cached inbox list and thread entries captured before a failed mutation.
 *
 * @param queryClient Active react-query client.
 * @param snapshot Snapshot returned by {@link applyInboxModify}, or undefined.
 */
export function restoreInboxSnapshot(
  queryClient: QueryClient,
  snapshot: InboxCacheSnapshot | undefined,
): void {
  if (!snapshot) return;
  for (const [key, data] of snapshot.lists) {
    queryClient.setQueryData(key, data);
  }
  for (const [key, data] of snapshot.threads) {
    queryClient.setQueryData(key, data);
  }
}

/**
 * Paginated inbox conversations matching `query`.
 *
 * Each loaded page also refreshes the cached Inbox unread count so the rail
 * badge stays in sync with any visible list.
 *
 * @param query View and optional filter parameters.
 */
export function useInboxList(
  query: InboxQuery,
): UseInfiniteQueryResult<InfiniteData<InboxListView>> {
  const queryClient = useQueryClient();
  return useInfiniteQuery({
    queryKey: groveKeys.inboxList(query),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }) => {
      const page = await groveClient.listInbox(query, pageParam, signal);
      queryClient.setQueryData<InboxUnreadView>(groveKeys.inboxUnread, { unread: page.unread });
      return page;
    },
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
}

/**
 * Unread conversation count in the Inbox view for the navigation rail.
 *
 * @returns The unread count, or 0 until the query loads.
 */
export function useInboxUnread(): number {
  const { data } = useQuery<InboxUnreadView, Error, number>({
    queryKey: groveKeys.inboxUnread,
    queryFn: ({ signal }) => groveClient.listInbox(UNREAD_COUNT_QUERY, null, signal),
    select: (view) => view.unread,
  });
  return data ?? 0;
}

/**
 * Read one inbox conversation and its letters; disabled when `threadId` is null.
 *
 * @param threadId Conversation thread id, or null when no conversation is open.
 */
export function useInboxThread(threadId: string | null): UseQueryResult<InboxThreadView> {
  return useQuery({
    queryKey: groveKeys.inboxThread(threadId ?? ""),
    queryFn: ({ signal }) => groveClient.getInboxThread(threadId!, signal),
    enabled: Boolean(threadId),
  });
}

/**
 * Optimistically mark conversations read/unread, pin, archive or relabel them.
 *
 * Suppresses global error toasts so callers can word their own error state.
 */
export function useModifyInbox(): UseMutationResult<InboxUnreadView, Error, InboxModifyRequest> {
  const queryClient = useQueryClient();
  return useMutation<InboxUnreadView, Error, InboxModifyRequest, InboxCacheSnapshot>({
    mutationFn: (change) => groveClient.modifyInbox(change),
    meta: { toast: false },
    onMutate: async (change) => {
      await queryClient.cancelQueries({ queryKey: groveKeys.inbox });
      return applyInboxModify(queryClient, change);
    },
    onError: (_error, _change, snapshot) => {
      restoreInboxSnapshot(queryClient, snapshot);
    },
    onSuccess: (answer) => {
      queryClient.setQueryData<InboxUnreadView>(groveKeys.inboxUnread, answer);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: groveKeys.inbox });
    },
  });
}

/**
 * Reply in an existing inbox conversation; never retries automatically.
 *
 * Resolves with the daemon's receipt for `delivered`, `rejected` and `unknown`
 * outcomes so callers inspect `stage`, `reason` and `detail` directly.
 */
export function useReplyInbox(): UseMutationResult<
  MailboxReceipt,
  Error,
  { threadId: string; reply: InboxReplyRequest }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ threadId, reply }) => groveClient.replyInbox(threadId, reply),
    retry: false,
    meta: { toast: false },
    onSuccess: (receipt) => {
      if (receipt.stage === DELIVERED_STAGE) {
        void queryClient.invalidateQueries({ queryKey: groveKeys.inbox });
      }
    },
  });
}

/**
 * Start a new inbox conversation with a workspace; never retries automatically.
 *
 * Resolves with the daemon's receipt for `delivered`, `rejected` and `unknown`
 * outcomes so callers inspect `stage`, `reason` and `detail` directly.
 */
export function useComposeInbox(): UseMutationResult<MailboxReceipt, Error, InboxComposeRequest> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (letter) => groveClient.composeInbox(letter),
    retry: false,
    meta: { toast: false },
    onSuccess: (receipt) => {
      if (receipt.stage === DELIVERED_STAGE) {
        void queryClient.invalidateQueries({ queryKey: groveKeys.inbox });
      }
    },
  });
}
