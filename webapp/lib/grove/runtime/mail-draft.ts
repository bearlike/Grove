"use client";

import type { MailboxAddress } from "@/lib/grove/api";
import type { QuestionPick } from "@/lib/grove/adapters/inbox";

/** Reminder metadata for a staged file persisted across reloads (never bytes, paths, or object URLs). */
export interface MailDraftFileReminder {
  readonly name: string;
  readonly size: number;
}

/** Local unsent reply and answer draft for one conversation thread. */
export interface ThreadMailDraft {
  readonly replyText: string;
  readonly replyFiles: readonly MailDraftFileReminder[];
  /** Message ID of the question letter the stored picks belong to. */
  readonly questionId: string | null;
  readonly picks: Readonly<Record<string, QuestionPick>>;
  readonly answerFiles: readonly MailDraftFileReminder[];
}

/** Local unsent new-message draft for the floating Compose window. */
export interface ComposeMailDraft {
  readonly recipient: MailboxAddress | null;
  readonly subject: string;
  readonly body: string;
  readonly files: readonly MailDraftFileReminder[];
}

/** Storage key prefix shared by all Grove Inbox tab drafts. */
export const MAIL_DRAFT_PREFIX = "grove-mail-draft:";

/** Empty thread draft value. */
export const EMPTY_THREAD_DRAFT: ThreadMailDraft = {
  replyText: "",
  replyFiles: [],
  questionId: null,
  picks: {},
  answerFiles: [],
};

/** Empty compose draft value. */
export const EMPTY_COMPOSE_DRAFT: ComposeMailDraft = {
  recipient: null,
  subject: "",
  body: "",
  files: [],
};

function mailStorage(): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

/**
 * Build the sessionStorage key for a signed-in user's mail draft.
 *
 * Args:
 *   subject: Signed-in principal subject; falls back to `"local"` when absent.
 *   scope: Thread ID for an existing conversation, or `"new"` for Compose.
 * Returns:
 *   Storage key of the form `grove-mail-draft:<subject>:<scope>`.
 */
export function mailDraftKey(subject: string | null | undefined, scope: string): string {
  const owner = subject?.trim() || "local";
  return `${MAIL_DRAFT_PREFIX}${owner}:${scope}`;
}

function isFileReminder(value: unknown): value is MailDraftFileReminder {
  return (
    !!value &&
    typeof value === "object" &&
    "name" in value &&
    typeof value.name === "string" &&
    "size" in value &&
    typeof value.size === "number" &&
    Number.isFinite(value.size) &&
    value.size >= 0
  );
}

function parseFileReminders(value: unknown): MailDraftFileReminder[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isFileReminder).map(({ name, size }) => ({ name, size }));
}

function parsePicks(value: unknown): Record<string, QuestionPick> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const out: Record<string, QuestionPick> = {};
  for (const [key, raw] of Object.entries(value as Record<string, unknown>)) {
    if (!raw || typeof raw !== "object") continue;
    const record = raw as Record<string, unknown>;
    const selectedIndexes = Array.isArray(record.selectedIndexes)
      ? record.selectedIndexes.filter((n): n is number => typeof n === "number" && Number.isInteger(n) && n >= 0)
      : [];
    const text = typeof record.text === "string" ? record.text : "";
    if (selectedIndexes.length > 0 || text.length > 0) {
      out[key] = { selectedIndexes, text };
    }
  }
  return out;
}

function parseAddress(value: unknown): MailboxAddress | null {
  if (!value || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  if (typeof record.workspace_id !== "string" || !record.workspace_id) return null;
  const agent = typeof record.agent === "string" ? record.agent : "";
  return { workspace_id: record.workspace_id, agent };
}

/**
 * Check whether a thread draft contains any unsent text, answer pick, or file reminder.
 *
 * Args:
 *   draft: Thread draft snapshot, or null/undefined.
 * Returns:
 *   True when the thread has unsent local work.
 */
export function hasThreadDraft(draft: ThreadMailDraft | null | undefined): boolean {
  if (!draft) return false;
  if (draft.replyText.trim().length > 0) return true;
  if (draft.replyFiles.length > 0 || draft.answerFiles.length > 0) return true;
  return Object.values(draft.picks).some(
    (pick) => pick.selectedIndexes.length > 0 || pick.text.trim().length > 0,
  );
}

/**
 * Check whether a compose draft contains any recipient, subject, body, or file reminder.
 *
 * Args:
 *   draft: Compose draft snapshot, or null/undefined.
 * Returns:
 *   True when Compose has unsent local work.
 */
export function hasComposeDraft(draft: ComposeMailDraft | null | undefined): boolean {
  if (!draft) return false;
  return (
    draft.recipient !== null ||
    draft.subject.trim().length > 0 ||
    draft.body.trim().length > 0 ||
    draft.files.length > 0
  );
}

/**
 * Read a thread draft from sessionStorage.
 *
 * Args:
 *   subject: Signed-in principal subject.
 *   threadId: Conversation thread ID.
 * Returns:
 *   Parsed `ThreadMailDraft`, or null if none is stored or storage is unreadable.
 */
export function readThreadDraft(
  subject: string | null | undefined,
  threadId: string,
): ThreadMailDraft | null {
  const store = mailStorage();
  if (!store || !threadId) return null;
  try {
    const raw = store.getItem(mailDraftKey(subject, threadId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object") return null;
    const draft: ThreadMailDraft = {
      replyText: typeof parsed.replyText === "string" ? parsed.replyText : "",
      replyFiles: parseFileReminders(parsed.replyFiles),
      questionId: typeof parsed.questionId === "string" ? parsed.questionId : null,
      picks: parsePicks(parsed.picks),
      answerFiles: parseFileReminders(parsed.answerFiles),
    };
    return hasThreadDraft(draft) ? draft : null;
  } catch {
    return null;
  }
}

/**
 * Persist or remove a thread draft in sessionStorage.
 *
 * Removes the storage entry when the draft is empty so Drafts stays accurate.
 *
 * Args:
 *   subject: Signed-in principal subject.
 *   threadId: Conversation thread ID.
 *   draft: Current thread draft state.
 */
export function writeThreadDraft(
  subject: string | null | undefined,
  threadId: string,
  draft: ThreadMailDraft,
): void {
  const store = mailStorage();
  if (!store || !threadId) return;
  const key = mailDraftKey(subject, threadId);
  try {
    if (!hasThreadDraft(draft)) {
      store.removeItem(key);
      return;
    }
    const sanitized: ThreadMailDraft = {
      replyText: draft.replyText,
      replyFiles: draft.replyFiles.map(({ name, size }) => ({ name, size })),
      questionId: draft.questionId,
      picks: draft.picks,
      answerFiles: draft.answerFiles.map(({ name, size }) => ({ name, size })),
    };
    store.setItem(key, JSON.stringify(sanitized));
  } catch {
    // Private browsing or quota errors never block sending or reading mail.
  }
}

/**
 * Clear a stored thread draft from sessionStorage.
 *
 * Args:
 *   subject: Signed-in principal subject.
 *   threadId: Conversation thread ID.
 */
export function clearThreadDraft(subject: string | null | undefined, threadId: string): void {
  const store = mailStorage();
  if (!store || !threadId) return;
  try {
    store.removeItem(mailDraftKey(subject, threadId));
  } catch {
    // Best-effort cleanup.
  }
}

/**
 * Read the Compose new-message draft from sessionStorage.
 *
 * Args:
 *   subject: Signed-in principal subject.
 * Returns:
 *   Parsed `ComposeMailDraft`, or null when empty or unavailable.
 */
export function readComposeDraft(subject: string | null | undefined): ComposeMailDraft | null {
  const store = mailStorage();
  if (!store) return null;
  try {
    const raw = store.getItem(mailDraftKey(subject, "new"));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object") return null;
    const draft: ComposeMailDraft = {
      recipient: parseAddress(parsed.recipient),
      subject: typeof parsed.subject === "string" ? parsed.subject : "",
      body: typeof parsed.body === "string" ? parsed.body : "",
      files: parseFileReminders(parsed.files),
    };
    return hasComposeDraft(draft) ? draft : null;
  } catch {
    return null;
  }
}

/**
 * Persist or remove the Compose new-message draft in sessionStorage.
 *
 * Args:
 *   subject: Signed-in principal subject.
 *   draft: Current compose draft state.
 */
export function writeComposeDraft(
  subject: string | null | undefined,
  draft: ComposeMailDraft,
): void {
  const store = mailStorage();
  if (!store) return;
  const key = mailDraftKey(subject, "new");
  try {
    if (!hasComposeDraft(draft)) {
      store.removeItem(key);
      return;
    }
    const sanitized: ComposeMailDraft = {
      recipient: draft.recipient
        ? { workspace_id: draft.recipient.workspace_id, agent: draft.recipient.agent || "" }
        : null,
      subject: draft.subject,
      body: draft.body,
      files: draft.files.map(({ name, size }) => ({ name, size })),
    };
    store.setItem(key, JSON.stringify(sanitized));
  } catch {
    // Private browsing or quota errors never block composing.
  }
}

/**
 * Clear the stored Compose draft from sessionStorage.
 *
 * Args:
 *   subject: Signed-in principal subject.
 */
export function clearComposeDraft(subject: string | null | undefined): void {
  const store = mailStorage();
  if (!store) return;
  try {
    store.removeItem(mailDraftKey(subject, "new"));
  } catch {
    // Best-effort cleanup.
  }
}

/**
 * List all thread IDs that currently have a saved draft for the signed-in user.
 *
 * Args:
 *   subject: Signed-in principal subject.
 * Returns:
 *   Map from thread ID to its stored `ThreadMailDraft`.
 */
export function listThreadDrafts(
  subject: string | null | undefined,
): Map<string, ThreadMailDraft> {
  const result = new Map<string, ThreadMailDraft>();
  const store = mailStorage();
  if (!store) return result;
  const prefix = `${MAIL_DRAFT_PREFIX}${subject?.trim() || "local"}:`;
  try {
    for (let i = 0; i < store.length; i += 1) {
      const key = store.key(i);
      if (!key || !key.startsWith(prefix)) continue;
      const scope = key.slice(prefix.length);
      if (!scope || scope === "new") continue;
      const draft = readThreadDraft(subject, scope);
      if (draft) result.set(scope, draft);
    }
  } catch {
    // Return whatever was readable.
  }
  return result;
}

/**
 * Remove every stored mail draft for the signed-in user (for sign-out cleanup).
 *
 * Args:
 *   subject: Signed-in principal subject.
 */
export function clearAllMailDrafts(subject: string | null | undefined): void {
  const store = mailStorage();
  if (!store) return;
  const prefix = `${MAIL_DRAFT_PREFIX}${subject?.trim() || "local"}:`;
  try {
    const keys: string[] = [];
    for (let i = 0; i < store.length; i += 1) {
      const key = store.key(i);
      if (key?.startsWith(prefix)) keys.push(key);
    }
    for (const key of keys) {
      store.removeItem(key);
    }
  } catch {
    // Best-effort cleanup.
  }
}
