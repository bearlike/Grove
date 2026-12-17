import { afterEach, describe, expect, it } from "vitest";

import {
  areAllQuestionsAnswered,
  answerLetterFor,
  buildAnswerItems,
  buildMailRecipients,
  conversationBelongsInDrafts,
  conversationHasParticipation,
  conversationShowsReplyArrow,
  conversationShowsSentPrefix,
  displayLabels,
  filterRecipients,
  formatMailFileSize,
  hasDuplicateRecipientTitle,
  isConversationUnread,
  isHighPriority,
  isQuestionAnswered,
  isQuestionStaleError,
  isWorkspaceAddress,
  lastDisplayedMessageId,
  mailboxAddressKey,
  mailFileCountError,
  openQuestionMessage,
  pairAnswersWithQuestions,
  parseMailView,
  questionLetterFor,
  receiptMessage,
  recipientForConversation,
  recommendedOptionLabel,
  sameMailboxAddress,
  senderInitials,
  sortConversations,
  utf8ByteLength,
} from "@/lib/grove/adapters/inbox";
import {
  GroveProtocolError,
  type DashboardSnapshotView,
  type InboxConversationView,
  type InboxMessageView,
  type InboxQuestion,
  type MailboxContact,
  type MailboxReceipt,
} from "@/lib/grove/api";
import {
  clearAllMailDrafts,
  clearComposeDraft,
  clearThreadDraft,
  hasComposeDraft,
  hasThreadDraft,
  listThreadDrafts,
  mailDraftKey,
  readComposeDraft,
  readThreadDraft,
  writeComposeDraft,
  writeThreadDraft,
} from "@/lib/grove/runtime/mail-draft";

function conv(over: Partial<InboxConversationView> = {}): InboxConversationView {
  return {
    thread_id: "mbx_0001",
    workspace: { workspace_id: "ws-1", agent: "" },
    workspace_title: "Release train",
    subject: "Choose rollout",
    labels: ["release"],
    pinned: false,
    archived: false,
    messages: 2,
    incoming: 1,
    unread: 1,
    files: 0,
    last_direction: "in",
    last_is_reply: false,
    preview: "Canary looked good.",
    last_at: "2026-12-10T10:00:00Z",
    ...over,
  };
}

function msg(over: Partial<InboxMessageView> = {}): InboxMessageView {
  return {
    id: "mbx_1",
    in_reply_to: null,
    direction: "in",
    body: "Hello",
    inbox: null,
    files: [],
    answered_by: null,
    created_at: "2026-12-10T10:00:00Z",
    read_at: "2026-12-10T10:05:00Z",
    ...over,
  };
}

function snapshotWithNodes(nodes: Array<{ node: string | null; repo: string; wsId: string; title: string }>): DashboardSnapshotView {
  return {
    node: "macbook",
    projects: nodes.map((entry) => ({
      repo_root: `/repos/${entry.repo}`,
      repo_name: entry.repo,
      node: entry.node,
      workspaces: [
        {
          state: {
            id: entry.wsId,
            title: entry.title,
            agent_name: "Claude",
          } as DashboardSnapshotView["projects"][number]["workspaces"][number]["state"],
        } as DashboardSnapshotView["projects"][number]["workspaces"][number],
      ],
    })) as DashboardSnapshotView["projects"],
  } as DashboardSnapshotView;
}

describe("mailbox address and initials helpers", () => {
  it("distinguishes workspace and human addresses and formats canonical keys", () => {
    expect(isWorkspaceAddress({ workspace_id: "abc", agent: "" })).toBe(true);
    expect(isWorkspaceAddress({ user_id: "usr_00000000111111111111111111111111" })).toBe(false);
    expect(mailboxAddressKey({ workspace_id: "abc", agent: "" })).toBe("abc");
    expect(mailboxAddressKey({ workspace_id: "abc", agent: "helper" })).toBe("abc/helper");
    expect(
      sameMailboxAddress({ workspace_id: "abc", agent: "" }, { workspace_id: "abc", agent: "" }),
    ).toBe(true);
    expect(
      sameMailboxAddress(
        { workspace_id: "abc", agent: "" },
        { workspace_id: "abc", agent: "helper" },
      ),
    ).toBe(false);
  });

  it("computes initials cleanly", () => {
    expect(senderInitials("Release train")).toBe("RT");
    expect(senderInitials("sync")).toBe("SY");
    expect(senderInitials("")).toBe("?");
  });
});

describe("conversation row state and view predicates", () => {
  it("computes unread, participation, reply arrow, sent prefix, and Drafts membership", () => {
    const incoming = conv({ unread: 2, messages: 3, incoming: 2, last_direction: "out", last_is_reply: true });
    expect(isConversationUnread(incoming)).toBe(true);
    expect(conversationHasParticipation(incoming)).toBe(true);
    expect(conversationShowsReplyArrow(incoming)).toBe(true);
    expect(conversationShowsSentPrefix(incoming, "inbox")).toBe(false);
    expect(conversationShowsSentPrefix(incoming, "sent")).toBe(true);

    const outgoingRoot = conv({ incoming: 0, messages: 1, unread: 0, last_direction: "out", last_is_reply: false });
    expect(conversationShowsReplyArrow(outgoingRoot)).toBe(false);
    expect(conversationShowsSentPrefix(outgoingRoot, "all")).toBe(true);

    expect(conversationBelongsInDrafts(conv({ archived: false }), true)).toBe(true);
    expect(conversationBelongsInDrafts(conv({ archived: true }), true)).toBe(false);
    expect(conversationBelongsInDrafts(conv({ archived: false }), false)).toBe(false);
  });

  it("sorts pinned conversations first, then newest first, with thread_id tie break", () => {
    const list = [
      conv({ thread_id: "a", pinned: false, last_at: "2026-12-10T12:00:00Z" }),
      conv({ thread_id: "b", pinned: true, last_at: "2026-12-09T09:00:00Z" }),
      conv({ thread_id: "c", pinned: false, last_at: "2026-12-10T12:00:00Z" }),
    ];
    expect(sortConversations(list).map((c) => c.thread_id)).toEqual(["b", "c", "a"]);
  });

  it("separates high priority flag from topic labels and parses views", () => {
    expect(isHighPriority(["release", "priority:high"])).toBe(true);
    expect(displayLabels(["release", "priority:high", "docs"])).toEqual(["release", "docs"]);
    expect(parseMailView("sent")).toBe("sent");
    expect(parseMailView("drafts")).toBe("drafts");
    expect(parseMailView("all")).toBe("all");
    expect(parseMailView("unknown")).toBe("inbox");
  });
});

describe("thread folding and open question resolution", () => {
  const q1: InboxQuestion = {
    id: "rollout",
    kind: "single_select",
    prompt: "How should we roll out?",
    options: [{ label: "10% (Recommended)" }, { label: "100%" }],
  };

  it("marks only the newest unanswered question letter as actionable", () => {
    const m1 = msg({ id: "m1", inbox: { schema_version: 1, questions: [q1] } });
    const m2 = msg({ id: "m2", body: "Follow up without questions" });
    expect(openQuestionMessage([m1, m2])?.id).toBe("m1");

    const answered = msg({ id: "m1", answered_by: "m3", inbox: { schema_version: 1, questions: [q1] } });
    const reply = msg({ id: "m3", direction: "out", in_reply_to: "m1", inbox: { schema_version: 1, answers: [{ selected_indexes: [0] }] } });
    expect(openQuestionMessage([answered, reply])).toBeNull();
    expect(answerLetterFor([answered, reply], answered)?.id).toBe("m3");
    expect(questionLetterFor([answered, reply], reply)?.id).toBe("m1");

    // A newer answered question supersedes an older unanswered one.
    const mOld = msg({ id: "m0", inbox: { schema_version: 1, questions: [q1] } });
    expect(openQuestionMessage([mOld, answered, reply])).toBeNull();
  });

  it("marks through the latest letter even when an older decision is still pending", () => {
    const ask = msg({ id: "m2", inbox: { schema_version: 1, questions: [q1] } });
    const latest = msg({ id: "m4", direction: "out" });
    expect(openQuestionMessage([ask, latest])).toBe(ask);
    expect(lastDisplayedMessageId([ask, latest])).toBe("m4");
  });
});

describe("answer readiness and QuestionAnswerItem building", () => {
  const single: InboxQuestion = {
    id: "q1",
    kind: "single_select",
    prompt: "Roll out?",
    options: [{ label: "Yes (Recommended)" }, { label: "No" }],
  };
  const multi: InboxQuestion = {
    id: "q2",
    kind: "multi_select",
    prompt: "Targets?",
    options: [{ label: "Web" }, { label: "API" }, { label: "CLI" }],
  };
  const free: InboxQuestion = {
    id: "q3",
    kind: "free_text",
    prompt: "Button label?",
    options: [],
  };

  it("checks readiness per kind and accepts written alternatives", () => {
    expect(isQuestionAnswered(single, undefined)).toBe(false);
    expect(isQuestionAnswered(single, { selectedIndexes: [0], text: "" })).toBe(true);
    expect(isQuestionAnswered(single, { selectedIndexes: [], text: "Wait until Monday" })).toBe(true);
    expect(isQuestionAnswered(multi, { selectedIndexes: [2, 0], text: "" })).toBe(true);
    expect(isQuestionAnswered(free, { selectedIndexes: [], text: "  " })).toBe(false);
    expect(isQuestionAnswered(free, { selectedIndexes: [], text: "Resume" })).toBe(true);

    expect(
      areAllQuestionsAnswered([single, free], {
        q1: { selectedIndexes: [0], text: "" },
        q3: { selectedIndexes: [], text: "Resume" },
      }),
    ).toBe(true);
  });

  it("builds ordered QuestionAnswerItem payloads and pairs them back for AnswerList", () => {
    const items = buildAnswerItems([single, multi, free], {
      q1: { selectedIndexes: [0], text: "Check after 30m" },
      q2: { selectedIndexes: [2, 0, 2], text: "" },
      q3: { selectedIndexes: [], text: "Resume here" },
    });
    expect(items).toEqual([
      { selected_indexes: [0], text: "Check after 30m" },
      { selected_indexes: [0, 2] },
      { text: "Resume here" },
    ]);

    const paired = pairAnswersWithQuestions([single, multi, free], items);
    expect(paired).toEqual([
      { prompt: "Roll out?", choices: ["Yes"], note: "Check after 30m" },
      { prompt: "Targets?", choices: ["Web", "CLI"], note: null },
      { prompt: "Button label?", choices: [], note: "Resume here" },
    ]);
    expect(recommendedOptionLabel("Start at 10% (Recommended)")).toEqual({
      text: "Start at 10%",
      recommended: true,
    });
  });
});

describe("recipient identity, search, and receipts", () => {
  const contacts: MailboxContact[] = [
    {
      address: { workspace_id: "ws-1", agent: "" },
      display_name: "Sync worker",
      provider: "Claude",
      runtime: "host",
      live: true,
    },
    {
      address: { workspace_id: "ws-2", agent: "sub" },
      display_name: "Sync worker",
      provider: "Codex",
      runtime: "remote",
      live: true,
    },
    {
      address: { user_id: "usr_00000000111111111111111111111111" },
      display_name: "Owner",
      provider: "human",
      runtime: "human",
      live: true,
    },
  ];

  it("skips human contacts, joins snapshot metadata, and includes node only for multi-node fleets", () => {
    const multiNode = snapshotWithNodes([
      { node: null, repo: "acme-api", wsId: "ws-1", title: "Sync worker" },
      { node: "build-02", repo: "acme-web", wsId: "ws-2", title: "Sync worker" },
    ]);
    const list = buildMailRecipients(contacts, multiNode);
    expect(list).toHaveLength(2);
    expect(list[0]).toMatchObject({
      addressKey: "ws-1",
      title: "Sync worker",
      project: "acme-api",
      node: "macbook",
      canReceiveFiles: true,
    });
    expect(list[1]).toMatchObject({
      addressKey: "ws-2/sub",
      project: "acme-web",
      node: "build-02",
      canReceiveFiles: false,
    });
    expect(hasDuplicateRecipientTitle(list, list[0]!)).toBe(true);
    expect(filterRecipients(list, "sync build-02").map((r) => r.addressKey)).toEqual(["ws-2/sub"]);

    const singleNode = snapshotWithNodes([
      { node: null, repo: "acme-api", wsId: "ws-1", title: "Sync worker" },
    ]);
    const singleList = buildMailRecipients(contacts.slice(0, 1), singleNode);
    expect(singleList[0]?.node).toBeNull();

    const fallback = recipientForConversation(
      conv({ workspace: { workspace_id: "killed-ws", agent: "" }, workspace_title: "Old run" }),
      list,
      multiNode,
    );
    expect(fallback.title).toBe("Old run");
    expect(fallback.live).toBe(false);
  });

  it("formats receipt outcomes and detects question_stale errors", () => {
    const delivered: MailboxReceipt = { stage: "delivered", created_at: "2026-12-10T10:00:00Z" };
    expect(receiptMessage(delivered)).toBeNull();

    const rejected: MailboxReceipt = {
      stage: "rejected",
      reason: "not_live",
      detail: "Workspace is paused.",
      created_at: "2026-12-10T10:00:00Z",
    };
    expect(receiptMessage(rejected, "Sync worker")).toEqual({
      tone: "error",
      text: "Workspace is paused.",
    });

    const unknown: MailboxReceipt = { stage: "unknown", created_at: "2026-12-10T10:00:00Z" };
    expect(receiptMessage(unknown)?.tone).toBe("warning");
    expect(receiptMessage(unknown)?.text).toContain("duplicate");

    expect(isQuestionStaleError(new GroveProtocolError("question_stale", "Stale", 409))).toBe(true);
    expect(isQuestionStaleError(new GroveProtocolError("other", "Nope", 400))).toBe(false);
    expect(utf8ByteLength("hello")).toBe(5);
    expect(mailFileCountError(10)).toBeNull();
    expect(mailFileCountError(11)).toContain("10");
    expect(formatMailFileSize(1536)).toBe("2 KB");
  });
});

describe("mail-draft sessionStorage persistence", () => {
  const store = new Map<string, string>();
  const mockSessionStorage: Storage = {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key) => store.get(key) ?? null,
    key: (index) => Array.from(store.keys())[index] ?? null,
    removeItem: (key) => {
      store.delete(key);
    },
    setItem: (key, value) => {
      store.set(key, value);
    },
  };

  afterEach(() => {
    store.clear();
    delete (globalThis as { window?: unknown }).window;
  });

  it("stores and scopes thread and compose drafts by subject and clears cleanly", () => {
    (globalThis as { window?: { sessionStorage: Storage } }).window = {
      sessionStorage: mockSessionStorage,
    };

    expect(mailDraftKey("alice", "mbx_1")).toBe("grove-mail-draft:alice:mbx_1");
    expect(mailDraftKey("alice", "new")).toBe("grove-mail-draft:alice:new");

    writeThreadDraft("alice", "mbx_1", {
      replyText: "Hold on",
      replyFiles: [{ name: "report.pdf", size: 2048 }],
      questionId: "m1",
      picks: { q1: { selectedIndexes: [1], text: "Because" } },
      answerFiles: [],
    });
    const readBack = readThreadDraft("alice", "mbx_1");
    expect(hasThreadDraft(readBack)).toBe(true);
    expect(readBack?.replyFiles).toEqual([{ name: "report.pdf", size: 2048 }]);
    expect(listThreadDrafts("alice").size).toBe(1);
    expect(listThreadDrafts("bob").size).toBe(0);

    writeComposeDraft("alice", {
      recipient: { workspace_id: "ws-1", agent: "" },
      subject: "Hello",
      body: "Body text",
      files: [{ name: "sample.csv", size: 120 }],
    });
    const compose = readComposeDraft("alice");
    expect(hasComposeDraft(compose)).toBe(true);
    expect(compose?.subject).toBe("Hello");

    clearThreadDraft("alice", "mbx_1");
    expect(readThreadDraft("alice", "mbx_1")).toBeNull();

    clearComposeDraft("alice");
    expect(readComposeDraft("alice")).toBeNull();

    writeThreadDraft("alice", "mbx_2", {
      replyText: "Temp",
      replyFiles: [],
      questionId: null,
      picks: {},
      answerFiles: [],
    });
    clearAllMailDrafts("alice");
    expect(listThreadDrafts("alice").size).toBe(0);
  });
});
