import { QueryClient, type InfiniteData } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import type {
  InboxConversationView,
  InboxListView,
  InboxQuery,
  InboxThreadView,
} from "@/lib/grove/api";
import { groveKeys } from "@/lib/grove/hooks";
import {
  applyInboxModify,
  patchInboxConversation,
  patchInboxList,
  patchInboxThread,
  restoreInboxSnapshot,
} from "@/lib/grove/hooks/inbox";

function makeConversation(
  overrides: Partial<InboxConversationView> = {},
): InboxConversationView {
  return {
    thread_id: "mbx_1",
    workspace: { workspace_id: "ws_1", agent: "" },
    workspace_title: "Worker",
    subject: "Status check",
    labels: ["review"],
    pinned: false,
    archived: false,
    messages: 2,
    incoming: 1,
    unread: 1,
    files: 0,
    last_direction: "in",
    last_is_reply: false,
    preview: "Ready for review.",
    last_at: "2026-08-10T07:00:00Z",
    ...overrides,
  };
}

function makeThread(
  conversation: InboxConversationView,
): InboxThreadView {
  return {
    conversation,
    messages: [
      {
        id: conversation.thread_id,
        in_reply_to: null,
        direction: "in",
        body: "Ready for review.",
        inbox: null,
        files: [],
        answered_by: null,
        created_at: "2026-08-10T07:00:00Z",
        read_at: null,
      },
    ],
  };
}

function makeList(
  conversations: InboxConversationView[],
  unread = 1,
): InfiniteData<InboxListView> {
  return {
    pages: [{ unread, conversations, next_cursor: null }],
    pageParams: [null],
  };
}

describe("inbox cache patchers", () => {
  it("flips archived without removing rows from cached list pages", () => {
    const first = makeConversation({ thread_id: "mbx_1" });
    const second = makeConversation({ thread_id: "mbx_2", unread: 0 });
    const list = makeList([first, second], 1);

    const patched = patchInboxList(list, { thread_ids: ["mbx_1"], archived: true });

    expect(patched.pages[0]!.conversations).toHaveLength(2);
    expect(patched.pages[0]!.conversations![0]!.archived).toBe(true);
    expect(patched.pages[0]!.conversations![1]).toBe(second);
    expect(patched.pages[0]!.unread).toBe(1);
  });

  it("zeroes unread on read:true without stamping message read_at or unrelated fields", () => {
    const row = makeConversation({ thread_id: "mbx_1", unread: 2, pinned: true, labels: ["ops"] });
    const list = makeList([row], 2);
    const thread = makeThread(row);

    const patchedList = patchInboxList(list, { thread_ids: ["mbx_1"], read: true });
    const patchedThread = patchInboxThread(thread, { thread_ids: ["mbx_1"], read: true });

    const listRow = patchedList.pages[0]!.conversations![0]!;
    expect(listRow.unread).toBe(0);
    expect(listRow.pinned).toBe(true);
    expect(listRow.archived).toBe(false);
    expect(listRow.labels).toEqual(["ops"]);
    expect(listRow.last_at).toBe(row.last_at);

    expect(patchedThread.conversation.unread).toBe(0);
    expect(patchedThread.messages![0]!.read_at).toBeNull();
  });

  it("sets unread to at least 1 on read:false only when incoming mail exists", () => {
    const incomingRow = makeConversation({ thread_id: "mbx_in", incoming: 1, unread: 0 });
    const sentOnly = makeConversation({ thread_id: "mbx_out", incoming: 0, unread: 0 });

    expect(
      patchInboxConversation(incomingRow, { thread_ids: ["mbx_in"], read: false }).unread,
    ).toBe(1);
    expect(
      patchInboxConversation(sentOnly, { thread_ids: ["mbx_out"], read: false }),
    ).toBe(sentOnly);
  });

  it("applies optimistic patches across list and thread caches and restores on rollback", () => {
    const queryClient = new QueryClient();
    const query: InboxQuery = { view: "inbox" };
    const row = makeConversation({ thread_id: "mbx_1", unread: 1, pinned: false, labels: ["a"] });
    const initialList = makeList([row], 1);
    const initialThread = makeThread(row);

    queryClient.setQueryData(groveKeys.inboxList(query), initialList);
    queryClient.setQueryData(groveKeys.inboxThread("mbx_1"), initialThread);

    const snapshot = applyInboxModify(queryClient, {
      thread_ids: ["mbx_1"],
      read: true,
      pinned: true,
      labels: ["b"],
    });

    const optimisticList = queryClient.getQueryData<InfiniteData<InboxListView>>(
      groveKeys.inboxList(query),
    );
    const optimisticThread = queryClient.getQueryData<InboxThreadView>(
      groveKeys.inboxThread("mbx_1"),
    );
    expect(optimisticList?.pages[0]!.conversations![0]).toMatchObject({
      unread: 0,
      pinned: true,
      labels: ["b"],
    });
    expect(optimisticThread?.conversation).toMatchObject({
      unread: 0,
      pinned: true,
      labels: ["b"],
    });

    restoreInboxSnapshot(queryClient, snapshot);

    expect(queryClient.getQueryData(groveKeys.inboxList(query))).toEqual(initialList);
    expect(queryClient.getQueryData(groveKeys.inboxThread("mbx_1"))).toEqual(initialThread);
  });
});
