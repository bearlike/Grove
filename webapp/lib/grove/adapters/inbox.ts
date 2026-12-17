import { GroveProtocolError } from "@/lib/grove/api";
import type {
  DashboardSnapshotView,
  HumanMailboxAddress,
  InboxConversationView,
  InboxMessageView,
  InboxQuestion,
  MailboxAddress,
  MailboxContact,
  MailboxReceipt,
  QuestionAnswerItem,
} from "@/lib/grove/api";
import { nodeLabel } from "./nodes";

/** Maximum number of files attached to one mail letter in either direction. */
export const MAX_MAIL_FILES = 10;

/** Maximum length of a mail subject, matching the daemon contract. */
export const MAX_MAIL_SUBJECT = 200;

/** Default UTF-8 body byte limit when the directory has not loaded yet. */
export const DEFAULT_BODY_LIMIT_BYTES = 65_536;

/** Label used to mark a conversation as high priority. */
export const PRIORITY_HIGH_LABEL = "priority:high";

/** All mail views shown in the index tab strip. */
export const MAIL_VIEWS = ["inbox", "sent", "drafts", "all"] as const;

/** View tabs in the Inbox index. */
export type MailView = (typeof MAIL_VIEWS)[number];

/** Views served directly by the daemon list route. */
export type ServerMailView = Exclude<MailView, "drafts">;

/** Error code returned by the daemon when an answer targets a superseded or answered question. */
export const QUESTION_STALE_CODE = "question_stale";

/** Notice shown when a 409 question_stale conflict occurs on answer send. */
export const STALE_QUESTION_MESSAGE =
  "Another answer or a newer question arrived. Reloading the conversation.";

/** Hint shown when the paperclip is disabled for a remote workspace. */
export const REMOTE_FILE_HINT =
  "This workspace runs on a remote runtime and cannot open uploaded files.";

/** Unsent choices and note for one question in a letter. */
export interface QuestionPick {
  readonly selectedIndexes: readonly number[];
  readonly text: string;
}

/** Resolved workspace recipient identity for Compose, filters, and letter details. */
export interface MailRecipient {
  readonly address: MailboxAddress;
  readonly addressKey: string;
  readonly title: string;
  readonly project: string | null;
  readonly node: string | null;
  readonly location: string;
  readonly provider: string;
  readonly runtime: "host" | "container" | "remote";
  readonly live: boolean;
  readonly canReceiveFiles: boolean;
}

/** One rendered question-and-answer pair inside an answered reply letter. */
export interface PairedAnswer {
  readonly prompt: string;
  readonly choices: readonly string[];
  readonly note: string | null;
}

/** User-facing status after attempting to send mail. */
export interface SendOutcomeMessage {
  readonly tone: "warning" | "error";
  readonly text: string;
}

/** One segment produced by autolinking plain text. */
export type TextSegment =
  | { readonly kind: "text"; readonly value: string }
  | { readonly kind: "link"; readonly value: string; readonly href: string };

/**
 * Check whether a mailbox address targets a workspace agent slot rather than a person.
 *
 * Args:
 *   address: Either address variant from the mailbox wire contract.
 * Returns:
 *   True when the address carries `workspace_id`.
 */
export function isWorkspaceAddress(
  address: MailboxAddress | HumanMailboxAddress | null | undefined,
): address is MailboxAddress {
  return address != null && "workspace_id" in address && typeof address.workspace_id === "string";
}

/**
 * Format a workspace mailbox address as its exact canonical Grove string.
 *
 * Args:
 *   address: Workspace address with `workspace_id` and optional `agent` slot.
 * Returns:
 *   `workspace_id/agent` when an agent slot is set, otherwise `workspace_id`.
 */
export function mailboxAddressKey(address: MailboxAddress): string {
  return address.agent ? `${address.workspace_id}/${address.agent}` : address.workspace_id;
}

/**
 * Compare two workspace mailbox addresses for exact equality.
 *
 * Args:
 *   left: First workspace address, or null/undefined.
 *   right: Second workspace address, or null/undefined.
 * Returns:
 *   True when both exist and match on `workspace_id` and `agent`.
 */
export function sameMailboxAddress(
  left: MailboxAddress | null | undefined,
  right: MailboxAddress | null | undefined,
): boolean {
  if (!left || !right) return false;
  return left.workspace_id === right.workspace_id && (left.agent || "") === (right.agent || "");
}

/**
 * Parse a URL view query parameter into a valid MailView.
 *
 * Args:
 *   value: Raw query string parameter, or null/undefined.
 * Returns:
 *   A valid `MailView`, defaulting to `"inbox"`.
 */
export function parseMailView(value: string | null | undefined): MailView {
  if (value === "sent" || value === "drafts" || value === "all" || value === "inbox") {
    return value;
  }
  return "inbox";
}

/**
 * Derive up to two uppercase initials for a sender avatar.
 *
 * Args:
 *   name: Workspace title or person name.
 * Returns:
 *   One or two uppercase characters, or `"?"` if the name is blank.
 */
export function senderInitials(name: string): string {
  const parts = name
    .trim()
    .split(/[\s/_-]+/)
    .filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0]!.slice(0, 2).toUpperCase();
  return `${parts[0]![0] ?? ""}${parts[1]![0] ?? ""}`.toUpperCase();
}

/**
 * Pick a deterministic avatar tone bucket (0..5) from an address or name.
 *
 * Args:
 *   key: Stable identifier such as `mailboxAddressKey`.
 * Returns:
 *   Integer from 0 to 5 inclusive.
 */
export function senderToneIndex(key: string): number {
  let hash = 0;
  for (const ch of key) {
    hash = (Math.imul(hash, 31) + ch.codePointAt(0)!) >>> 0;
  }
  return hash % 6;
}

/**
 * Check whether a conversation currently has unread incoming mail.
 *
 * Args:
 *   conversation: Conversation summary row.
 * Returns:
 *   True when `unread > 0`.
 */
export function isConversationUnread(conversation: InboxConversationView): boolean {
  return conversation.unread > 0;
}

/**
 * Check whether a label list marks high priority.
 *
 * Args:
 *   labels: Conversation labels, or undefined.
 * Returns:
 *   True when `priority:high` is present.
 */
export function isHighPriority(labels: readonly string[] | undefined): boolean {
  return labels?.includes(PRIORITY_HIGH_LABEL) ?? false;
}

/**
 * Return user-visible topic labels without the reserved priority flag.
 *
 * Args:
 *   labels: Conversation labels, or undefined.
 * Returns:
 *   Array of labels excluding `priority:high`.
 */
export function displayLabels(labels: readonly string[] | undefined): string[] {
  return (labels ?? []).filter((label) => label !== PRIORITY_HIGH_LABEL);
}

/**
 * Check whether the person has sent at least one letter in a conversation.
 *
 * Args:
 *   conversation: Conversation summary row.
 * Returns:
 *   True when total messages exceed incoming messages.
 */
export function conversationHasParticipation(conversation: InboxConversationView): boolean {
  return conversation.messages > conversation.incoming;
}

/**
 * Check whether a conversation row should show the trailing reply arrow.
 *
 * Args:
 *   conversation: Conversation summary row.
 * Returns:
 *   True only when the newest letter is an outgoing reply by the person.
 */
export function conversationShowsReplyArrow(conversation: InboxConversationView): boolean {
  return conversation.last_direction === "out" && conversation.last_is_reply;
}

/**
 * Check whether a row should prefix the workspace name with "To: ".
 *
 * Args:
 *   conversation: Conversation summary row.
 *   view: Active mail view tab.
 * Returns:
 *   True in Sent view or for an outgoing-only conversation.
 */
export function conversationShowsSentPrefix(
  conversation: InboxConversationView,
  view: MailView,
): boolean {
  return view === "sent" || conversation.incoming === 0;
}

/**
 * Check whether a conversation belongs in the local Drafts view.
 *
 * Args:
 *   conversation: Conversation summary row.
 *   hasDraft: Whether local unsent reply, answer, or file work exists for this thread.
 * Returns:
 *   True when the conversation is not archived and has local draft work.
 */
export function conversationBelongsInDrafts(
  conversation: InboxConversationView,
  hasDraft: boolean,
): boolean {
  return !conversation.archived && hasDraft;
}

/**
 * Sort conversations pinned first, then newest activity first, with stable thread_id tie break.
 *
 * Args:
 *   conversations: Unordered conversation rows.
 * Returns:
 *   New sorted array without mutating the input.
 */
export function sortConversations(
  conversations: readonly InboxConversationView[],
): InboxConversationView[] {
  return [...conversations].sort((a, b) => {
    const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
    if (pinDiff !== 0) return pinDiff;
    const timeDiff = Date.parse(b.last_at) - Date.parse(a.last_at);
    if (!Number.isNaN(timeDiff) && timeDiff !== 0) return timeDiff;
    if (b.last_at !== a.last_at) return b.last_at.localeCompare(a.last_at);
    return b.thread_id.localeCompare(a.thread_id);
  });
}

/**
 * Find the single letter in a thread that can still accept structured answers.
 *
 * Only the newest letter carrying questions can be answered, and only while no
 * reply has answered it (`answered_by` is null/undefined).
 *
 * Args:
 *   messages: Letters in the thread, oldest first.
 * Returns:
 *   The actionable question letter, or null if none can be answered.
 */
export function openQuestionMessage(
  messages: readonly InboxMessageView[],
): InboxMessageView | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const msg = messages[i]!;
    if ((msg.inbox?.questions?.length ?? 0) > 0) {
      return msg.answered_by ? null : msg;
    }
  }
  return null;
}

/**
 * Return the ID of the last letter currently displayed in a thread.
 *
 * Args:
 *   messages: Letters in the thread, oldest first.
 * Returns:
 *   Message ID of the last letter, or null for an empty list.
 */
export function lastDisplayedMessageId(messages: readonly InboxMessageView[]): string | null {
  return messages.length > 0 ? messages[messages.length - 1]!.id : null;
}

/**
 * Find the reply letter that answered a given question letter.
 *
 * Args:
 *   messages: Letters in the thread.
 *   questionMessage: Letter that asked the questions.
 * Returns:
 *   The matching answer letter, or null if unanswered or missing.
 */
export function answerLetterFor(
  messages: readonly InboxMessageView[],
  questionMessage: InboxMessageView,
): InboxMessageView | null {
  if (!questionMessage.answered_by) return null;
  return messages.find((msg) => msg.id === questionMessage.answered_by) ?? null;
}

/**
 * Find the original question letter that an answer letter replied to.
 *
 * Args:
 *   messages: Letters in the thread.
 *   answerMessage: Outgoing letter carrying `inbox.answers`.
 * Returns:
 *   The question letter, or null if not present in the thread.
 */
export function questionLetterFor(
  messages: readonly InboxMessageView[],
  answerMessage: InboxMessageView,
): InboxMessageView | null {
  if (answerMessage.in_reply_to) {
    const byParent = messages.find(
      (msg) => msg.id === answerMessage.in_reply_to && (msg.inbox?.questions?.length ?? 0) > 0,
    );
    if (byParent) return byParent;
  }
  return (
    messages.find(
      (msg) => msg.answered_by === answerMessage.id && (msg.inbox?.questions?.length ?? 0) > 0,
    ) ?? null
  );
}

/**
 * Separate a trailing "(Recommended)" suffix from an option label for display.
 *
 * Recommendation is text advice only and never preselects an option.
 *
 * Args:
 *   label: Raw option label from the question payload.
 * Returns:
 *   The cleaned label text and whether "(Recommended)" appeared at the end.
 */
export function recommendedOptionLabel(label: string): {
  readonly text: string;
  readonly recommended: boolean;
} {
  const cleaned = label.replace(/\s*\(Recommended\)\s*$/i, "");
  return { text: cleaned, recommended: cleaned !== label };
}

/**
 * Check whether one question has a valid answer in the current draft.
 *
 * Args:
 *   question: Question definition from the letter.
 *   pick: Current draft pick for that question, or undefined.
 * Returns:
 *   True when the draft satisfies the question kind's requirement.
 */
export function isQuestionAnswered(
  question: InboxQuestion,
  pick: QuestionPick | undefined,
): boolean {
  if (!pick) return false;
  const hasText = pick.text.trim().length > 0;
  if (question.kind === "free_text") {
    return hasText;
  }
  const optionCount = question.options?.length ?? 0;
  const validIndexes = pick.selectedIndexes.filter((idx) => idx >= 0 && idx < optionCount);
  if (question.kind === "single_select") {
    return validIndexes.length === 1 || hasText;
  }
  return validIndexes.length > 0 || hasText;
}

/**
 * Check whether every question in a letter has a complete answer.
 *
 * Args:
 *   questions: Ordered list of questions in the letter.
 *   picks: Draft picks keyed by question id.
 * Returns:
 *   True when there is at least one question and every question is answered.
 */
export function areAllQuestionsAnswered(
  questions: readonly InboxQuestion[],
  picks: Readonly<Record<string, QuestionPick>>,
): boolean {
  return questions.length > 0 && questions.every((q) => isQuestionAnswered(q, picks[q.id]));
}

/**
 * Build ordered `QuestionAnswerItem` entries ready for `InboxReplyRequest.answers`.
 *
 * Args:
 *   questions: Ordered questions from the target letter.
 *   picks: Draft picks keyed by question id.
 * Returns:
 *   One `QuestionAnswerItem` per question in question order, with sorted unique indexes.
 */
export function buildAnswerItems(
  questions: readonly InboxQuestion[],
  picks: Readonly<Record<string, QuestionPick>>,
): QuestionAnswerItem[] {
  return questions.map((question) => {
    const pick = picks[question.id];
    const trimmed = pick?.text.trim() ?? "";
    const optionCount = question.options?.length ?? 0;
    const validIndexes = Array.from(
      new Set((pick?.selectedIndexes ?? []).filter((idx) => idx >= 0 && idx < optionCount)),
    ).sort((a, b) => a - b);

    const item: QuestionAnswerItem = {};
    if (question.kind !== "free_text" && validIndexes.length > 0) {
      item.selected_indexes = question.kind === "single_select" ? [validIndexes[0]!] : validIndexes;
    }
    if (trimmed.length > 0) {
      item.text = trimmed;
    }
    return item;
  });
}

/**
 * Pair an answered reply's `QuestionAnswerItem` list with the original prompts and option labels.
 *
 * Args:
 *   questions: Original questions from the asking letter (may be empty if unavailable).
 *   answers: Answers recorded on the outgoing reply letter.
 * Returns:
 *   Ordered list of prompt, chosen option labels, and optional qualifying note.
 */
export function pairAnswersWithQuestions(
  questions: readonly InboxQuestion[],
  answers: readonly QuestionAnswerItem[],
): PairedAnswer[] {
  return answers.map((answer, index) => {
    const question = questions[index];
    const prompt = question?.prompt ?? `Question ${index + 1}`;
    const options = question?.options ?? [];
    const choices = (answer.selected_indexes ?? []).map((optIdx) => {
      const option = options[optIdx];
      return option ? recommendedOptionLabel(option.label).text : `Option ${optIdx + 1}`;
    });
    const note = answer.text?.trim() ? answer.text.trim() : null;
    return { prompt, choices, note };
  });
}

/**
 * Join mailbox contacts with dashboard workspace activity to build recipient identities.
 *
 * Skips human contacts (`runtime === "human"`) and non-workspace addresses.
 * Includes the node only when the fleet spans multiple nodes.
 *
 * Args:
 *   contacts: Contacts returned by `GET /mailboxes/contacts`.
 *   snapshot: Dashboard snapshot for workspace titles, projects, and nodes.
 * Returns:
 *   Array of resolved `MailRecipient` entries, keyed by full address.
 */
export function buildMailRecipients(
  contacts: readonly MailboxContact[] | undefined,
  snapshot: DashboardSnapshotView | null | undefined,
): MailRecipient[] {
  if (!contacts || contacts.length === 0) return [];

  const workspaceMeta = new Map<
    string,
    { readonly title: string; readonly project: string; readonly node: string | null }
  >();
  for (const project of snapshot?.projects ?? []) {
    const resolvedNode = nodeLabel(snapshot, project.node);
    for (const row of project.workspaces ?? []) {
      workspaceMeta.set(row.state.id, {
        title: row.state.title || row.state.id,
        project: project.repo_name,
        node: resolvedNode,
      });
    }
  }

  const out: MailRecipient[] = [];
  for (const contact of contacts) {
    if (contact.runtime === "human" || !isWorkspaceAddress(contact.address)) continue;
    const meta = workspaceMeta.get(contact.address.workspace_id);
    const title = meta?.title || contact.display_name || contact.address.workspace_id;
    const project = meta?.project ?? null;
    const node = meta?.node ?? null;
    const location = [project, node].filter(Boolean).join(" · ");
    out.push({
      address: contact.address,
      addressKey: mailboxAddressKey(contact.address),
      title,
      project,
      node,
      location,
      provider: contact.provider,
      runtime: contact.runtime,
      live: contact.live,
      canReceiveFiles: contact.runtime !== "remote",
    });
  }
  return out;
}

/**
 * Check whether another recipient in the directory shares the same title.
 *
 * Args:
 *   recipients: Full list of resolved recipients.
 *   target: Recipient to test against the directory.
 * Returns:
 *   True when at least one other address has the identical title.
 */
export function hasDuplicateRecipientTitle(
  recipients: readonly MailRecipient[],
  target: Pick<MailRecipient, "addressKey" | "title">,
): boolean {
  return recipients.some(
    (other) => other.addressKey !== target.addressKey && other.title === target.title,
  );
}

/**
 * Filter recipients by space-separated search terms across title, project, node, provider, and Grove address.
 *
 * Args:
 *   recipients: Resolved workspace recipients.
 *   query: Free-form search string typed into the To field.
 * Returns:
 *   Matching recipients in original order.
 */
export function filterRecipients(
  recipients: readonly MailRecipient[],
  query: string,
): MailRecipient[] {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return [...recipients];
  return recipients.filter((recipient) => {
    const haystack = [
      recipient.title,
      recipient.project ?? "",
      recipient.node ?? "",
      recipient.provider,
      recipient.addressKey,
    ]
      .join(" ")
      .toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}

/**
 * Resolve recipient identity for an existing conversation, falling back cleanly if the workspace was killed.
 *
 * Args:
 *   conversation: Conversation summary row.
 *   recipients: Live directory recipients from `buildMailRecipients`.
 *   snapshot: Dashboard snapshot for project/node fallback.
 * Returns:
 *   A `MailRecipient` describing the conversation's workspace endpoint.
 */
export function recipientForConversation(
  conversation: InboxConversationView,
  recipients: readonly MailRecipient[],
  snapshot: DashboardSnapshotView | null | undefined,
): MailRecipient {
  const key = mailboxAddressKey(conversation.workspace);
  const existing = recipients.find((r) => r.addressKey === key);
  if (existing) return existing;

  for (const project of snapshot?.projects ?? []) {
    const found = (project.workspaces ?? []).find(
      (ws) => ws.state.id === conversation.workspace.workspace_id,
    );
    if (found) {
      const node = nodeLabel(snapshot, project.node);
      return {
        address: conversation.workspace,
        addressKey: key,
        title: found.state.title || conversation.workspace_title || key,
        project: project.repo_name,
        node,
        location: [project.repo_name, node].filter(Boolean).join(" · "),
        provider: found.state.agent_name || "",
        runtime: "host",
        live: false,
        canReceiveFiles: true,
      };
    }
  }

  return {
    address: conversation.workspace,
    addressKey: key,
    title: conversation.workspace_title || key,
    project: null,
    node: null,
    location: "",
    provider: "",
    runtime: "host",
    live: false,
    canReceiveFiles: true,
  };
}

/**
 * Translate a `MailboxReceipt` into an inline error or warning message when delivery did not confirm.
 *
 * Args:
 *   receipt: Receipt returned by Compose or Reply.
 *   recipientTitle: Human-readable workspace name for fallback wording.
 * Returns:
 *   Message and severity for `rejected` or `unknown`, or null for `delivered`.
 */
export function receiptMessage(
  receipt: MailboxReceipt,
  recipientTitle?: string,
): SendOutcomeMessage | null {
  if (receipt.stage === "delivered") return null;
  if (receipt.stage === "unknown") {
    const detail = receipt.detail?.trim();
    return {
      tone: "warning",
      text: detail
        ? `${detail} Delivery could not be confirmed. Your draft is kept here; check the workspace before retrying to avoid a duplicate.`
        : "Delivery could not be confirmed. Your draft is kept here; check the workspace before retrying to avoid a duplicate.",
    };
  }
  const detail = receipt.detail?.trim();
  if (detail) {
    return { tone: "error", text: detail };
  }
  const target = recipientTitle || "This workspace";
  switch (receipt.reason) {
    case "not_live":
      return {
        tone: "error",
        text: `Not sent. ${target} is not running. Your draft is still here.`,
      };
    case "too_large":
      return {
        tone: "error",
        text: "Not sent. This message exceeds the size limit. Your draft is still here.",
      };
    case "invalid_reference":
      return {
        tone: "error",
        text: "Not sent. One or more attached files could not be used. Your draft is still here.",
      };
    default:
      return {
        tone: "error",
        text: "Not sent. Delivery was refused. Your draft is still here.",
      };
  }
}

/**
 * Detect an HTTP 409 `question_stale` conflict thrown by the client.
 *
 * Args:
 *   error: Caught error from `useReplyInbox`.
 * Returns:
 *   True when `error` is a `GroveProtocolError` with code `question_stale`.
 */
export function isQuestionStaleError(error: unknown): boolean {
  return error instanceof GroveProtocolError && error.code === QUESTION_STALE_CODE;
}

/**
 * Split plain text into literal text and autolinked http(s) URL segments.
 *
 * Args:
 *   text: Plain text letter body.
 * Returns:
 *   Ordered segments; never produces HTML or non-http(s) URLs.
 */
export function linkifyPlainText(text: string): TextSegment[] {
  if (!text) return [];
  const pattern = /https?:\/\/[^\s<>]+/g;
  const segments: TextSegment[] = [];
  let cursor = 0;

  for (const match of text.matchAll(pattern)) {
    const index = match.index ?? 0;
    if (index > cursor) {
      segments.push({ kind: "text", value: text.slice(cursor, index) });
    }
    let url = match[0];
    let trailing = "";
    // Strip sentence punctuation that commonly sits immediately after a URL.
    while (url.length > 0 && /[.,;:!?)\]]$/.test(url)) {
      const last = url[url.length - 1]!;
      if (last === ")" && (url.match(/\(/g)?.length ?? 0) >= (url.match(/\)/g)?.length ?? 0)) {
        break;
      }
      trailing = last + trailing;
      url = url.slice(0, -1);
    }
    if (url.length > 0) {
      segments.push({ kind: "link", value: url, href: url });
    }
    if (trailing.length > 0) {
      segments.push({ kind: "text", value: trailing });
    }
    cursor = index + match[0].length;
  }

  if (cursor < text.length) {
    segments.push({ kind: "text", value: text.slice(cursor) });
  }
  return segments;
}

/**
 * Measure the UTF-8 byte length of a message body.
 *
 * Args:
 *   text: Plain text string.
 * Returns:
 *   Byte count encoded as UTF-8.
 */
export function utf8ByteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

/**
 * Validate the Mail file count cap (10 files per letter).
 *
 * Args:
 *   count: Total staged files for one letter.
 * Returns:
 *   Error sentence if over the cap, otherwise null.
 */
export function mailFileCountError(count: number): string | null {
  if (count <= MAX_MAIL_FILES) return null;
  return `Attach at most ${MAX_MAIL_FILES} files per message.`;
}

/**
 * Format a byte count for display in file trays.
 *
 * Args:
 *   bytes: Decoded file size in bytes.
 * Returns:
 *   Short human-readable size string (B, KB, or MB).
 */
export function formatMailFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
