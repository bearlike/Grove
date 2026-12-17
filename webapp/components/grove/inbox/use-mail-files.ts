"use client";

import { useCallback, useRef, useState } from "react";

import {
  attachmentError,
  mailFileCountError,
  MAX_MAIL_FILES,
} from "@/lib/grove/adapters";
import { groveClient } from "@/lib/grove/hooks";
import type { MailDraftFileReminder } from "@/lib/grove/runtime/mail-draft";

/** One file staged in Compose, Reply, or QuestionGroup. */
export interface StagedMailFile {
  readonly id: string;
  readonly name: string;
  readonly size: number;
  /** Real File object held in memory; null after reload until reattached. */
  readonly file: File | null;
  readonly uploadedId?: string;
  readonly uploadedWorkspaceId?: string;
  readonly state: "ready" | "missing" | "uploading" | "done" | "error";
  readonly error?: string;
}

/** Result of uploading every staged file before sending mail. */
export type MailUploadResult =
  | { readonly ok: true; readonly attachmentIds: string[] }
  | { readonly ok: false; readonly error: string };

/** Structural clipboard payload accepted by `clipboardPastedFiles` and `handleMailPaste`. */
export interface MailClipboardData {
  readonly files?: ArrayLike<File> | null;
  readonly items?: ArrayLike<{
    readonly kind: string;
    getAsFile(): File | null;
  }> | null;
}

/** Result of validating and staging incoming files against the current tray. */
export type StageMailFilesResult =
  | { readonly ok: true; readonly items: readonly StagedMailFile[] }
  | { readonly ok: false; readonly error: string };

/** Controller shared by Compose, Reply, and QuestionGroup for staging and uploading files. */
export interface MailFilesController {
  readonly items: readonly StagedMailFile[];
  readonly error: string | null;
  readonly uploading: boolean;
  readonly hasMissing: boolean;
  readonly addFiles: (files: FileList | readonly File[]) => void;
  readonly removeFile: (id: string) => void;
  readonly clear: () => void;
  readonly restoreReminders: (reminders: readonly MailDraftFileReminder[]) => void;
  readonly uploadAll: (workspaceId: string) => Promise<MailUploadResult>;
  readonly clearError: () => void;
  readonly reportError?: (message: string) => void;
}

const PASTED_IMAGE_EXTENSION: Readonly<Record<string, string>> = {
  "image/png": "png",
  "image/jpeg": "jpg",
  "image/gif": "gif",
  "image/webp": "webp",
  "image/svg+xml": "svg",
  "image/bmp": "bmp",
  "image/avif": "avif",
};

function normalizePastedFile(file: File): File {
  if (file.name.trim().length > 0) return file;
  const ext = PASTED_IMAGE_EXTENSION[file.type.toLowerCase()];
  const fallbackName = ext ? `pasted-image.${ext}` : "pasted-file";
  return new File([file], fallbackName, {
    type: file.type || "application/octet-stream",
    lastModified: file.lastModified || Date.now(),
  });
}

/**
 * Extract pasted images and files from a clipboard payload without duplicating.
 *
 * Reads `clipboardData.files` first (matching the workspace and launch
 * composers), and falls back to file-kind `clipboardData.items` when a browser
 * omits `files` for copied screenshots or images.
 *
 * Args:
 *   data: Clipboard `DataTransfer` (or structural equivalent).
 * Returns:
 *   Array of pasted `File` objects, empty for plain-text pastes.
 */
export function clipboardPastedFiles(data: MailClipboardData | null | undefined): File[] {
  if (!data) return [];
  const direct = data.files ? Array.from(data.files) : [];
  if (direct.length > 0) {
    return direct.map(normalizePastedFile);
  }
  const fromItems: File[] = [];
  if (data.items) {
    for (const item of Array.from(data.items)) {
      if (item.kind !== "file") continue;
      const file = item.getAsFile();
      if (file) fromItems.push(normalizePastedFile(file));
    }
  }
  return fromItems;
}

/**
 * Route file- and image-bearing clipboard pastes into the shared mail staging
 * controller while leaving plain-text pastes completely native.
 *
 * Mirrors workspace/launch composer paste: only intercepts when clipboard
 * carries files, enforces remote/recipient `canAttach` guards, and delegates
 * size and count limits to `files.addFiles`.
 *
 * Args:
 *   event: Clipboard event from a mail textarea.
 *   options: Staging controller, attachment guard, disabled flag, and refusal hint.
 * Returns:
 *   True when a file/image paste was intercepted, false when native text paste proceeded.
 */
export function handleMailPaste(
  event: {
    readonly clipboardData: MailClipboardData | null | undefined;
    readonly preventDefault: () => void;
  },
  options: {
    readonly files: Pick<MailFilesController, "addFiles" | "reportError">;
    readonly canAttach: boolean;
    readonly disabled?: boolean;
    readonly blockedMessage?: string;
  },
): boolean {
  const pasted = clipboardPastedFiles(event.clipboardData);
  if (pasted.length === 0) return false;
  event.preventDefault();
  if (options.disabled) return true;
  if (!options.canAttach) {
    if (options.blockedMessage) {
      options.files.reportError?.(options.blockedMessage);
    }
    return true;
  }
  options.files.addFiles(pasted);
  return true;
}

let nextFileSeq = 0;
function makeFileId(): string {
  nextFileSeq += 1;
  return `mail-file-${nextFileSeq}`;
}

/**
 * Validate incoming picked or pasted files and merge them into the staged list.
 *
 * Enforces per-file byte limits (`attachmentError`) and the per-message file
 * cap (`MAX_MAIL_FILES`), matching missing draft reminders in place first.
 *
 * Args:
 *   existing: Currently staged items.
 *   incoming: Newly picked or pasted files.
 * Returns:
 *   Updated staged list on success, or the first validation error.
 */
export function stageMailFiles(
  existing: readonly StagedMailFile[],
  incoming: FileList | readonly File[],
): StageMailFilesResult {
  const picked = Array.from(incoming);
  if (picked.length === 0) return { ok: true, items: existing };

  for (const file of picked) {
    const sizeErr = attachmentError(file);
    if (sizeErr) return { ok: false, error: sizeErr };
  }

  const next = [...existing];
  for (const file of picked) {
    const slot = next.findIndex(
      (entry) => !entry.file && entry.name === file.name && entry.size === file.size,
    );
    const staged: StagedMailFile = {
      id: slot >= 0 ? next[slot]!.id : makeFileId(),
      name: file.name,
      size: file.size,
      file,
      state: "ready",
    };
    if (slot >= 0) next[slot] = staged;
    else next.push(staged);
    const error = mailFileCountError(next.length);
    if (error) return { ok: false, error };
  }

  return { ok: true, items: next };
}

/**
 * Convert staged items into safe name-and-size reminders for sessionStorage.
 *
 * Args:
 *   items: Current staged file items.
 * Returns:
 *   Reminders containing only file names and decoded byte sizes.
 */
export function remindersFromStaged(items: readonly StagedMailFile[]): MailDraftFileReminder[] {
  return items.map(({ name, size }) => ({ name, size }));
}

/**
 * Upload every staged file sequentially to the destination workspace before sending a letter.
 *
 * Reuses an already-completed upload ID only when it belongs to the same
 * workspace and draft attempt. Stops on the first failure without sending the
 * letter so the user can retry or remove the failing item.
 *
 * Args:
 *   workspaceId: Receiving workspace ID.
 *   items: Current staged items.
 *   onUpdate: Callback to update the staged list with per-item progress/errors.
 * Returns:
 *   `{ ok: true, attachmentIds }` on full success, or `{ ok: false, error }`.
 */
export async function uploadStagedMailFiles(
  workspaceId: string,
  items: readonly StagedMailFile[],
  onUpdate: (next: readonly StagedMailFile[]) => void,
): Promise<MailUploadResult> {
  if (items.length === 0) return { ok: true, attachmentIds: [] };
  if (items.some((item) => item.file === null && !item.uploadedId)) {
    return {
      ok: false,
      error: "Reattach or remove the missing files before sending.",
    };
  }

  let current = [...items];
  const attachmentIds: string[] = [];

  for (let i = 0; i < current.length; i += 1) {
    const item = current[i]!;
    if (item.uploadedId && item.uploadedWorkspaceId === workspaceId) {
      attachmentIds.push(item.uploadedId);
      continue;
    }
    if (!item.file) {
      const msg = `${item.name} must be reattached before sending.`;
      current = current.map((entry, idx) =>
        idx === i ? { ...entry, state: "missing", error: msg } : entry,
      );
      onUpdate(current);
      return { ok: false, error: msg };
    }

    current = current.map((entry, idx) =>
      idx === i ? { ...entry, state: "uploading", error: undefined } : entry,
    );
    onUpdate(current);

    try {
      const uploaded = await groveClient.uploadAttachment(workspaceId, item.name, item.file);
      attachmentIds.push(uploaded.id);
      current = current.map((entry, idx) =>
        idx === i
          ? {
              ...entry,
              uploadedId: uploaded.id,
              uploadedWorkspaceId: workspaceId,
              state: "done",
              error: undefined,
            }
          : entry,
      );
      onUpdate(current);
    } catch (caught) {
      const detail =
        caught instanceof Error && caught.message.trim()
          ? caught.message.trim()
          : "Upload failed.";
      const msg = `Could not upload ${item.name}: ${detail}`;
      current = current.map((entry, idx) =>
        idx === i ? { ...entry, state: "error", error: detail } : entry,
      );
      onUpdate(current);
      return { ok: false, error: msg };
    }
  }

  return { ok: true, attachmentIds };
}

/**
 * Shared file-staging hook used by Compose, Reply, and QuestionGroup.
 *
 * Args:
 *   onChangeReminders: Optional callback notified whenever the persisted reminder list changes.
 * Returns:
 *   A `MailFilesController` managing staged `File` objects, reminders, validation, and uploads.
 */
export function useMailFiles(
  onChangeReminders?: (reminders: readonly MailDraftFileReminder[]) => void,
): MailFilesController {
  const [items, setItems] = useState<readonly StagedMailFile[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);

  const itemsRef = useRef<readonly StagedMailFile[]>(items);
  itemsRef.current = items;
  const onChangeRef = useRef(onChangeReminders);
  onChangeRef.current = onChangeReminders;

  const commit = useCallback((next: readonly StagedMailFile[], notify = true) => {
    itemsRef.current = next;
    setItems(next);
    if (notify) {
      onChangeRef.current?.(remindersFromStaged(next));
    }
  }, []);

  const addFiles = useCallback(
    (incoming: FileList | readonly File[]) => {
      const picked = Array.from(incoming);
      if (picked.length === 0) return;

      const result = stageMailFiles(itemsRef.current, picked);
      if (!result.ok) {
        setError(result.error);
        return;
      }

      setError(null);
      commit(result.items, true);
    },
    [commit],
  );

  const removeFile = useCallback(
    (id: string) => {
      setError(null);
      const next = itemsRef.current.filter((item) => item.id !== id);
      commit(next, true);
    },
    [commit],
  );

  const clear = useCallback(() => {
    setError(null);
    commit([], true);
  }, [commit]);

  const restoreReminders = useCallback(
    (reminders: readonly MailDraftFileReminder[]) => {
      setError(null);
      const next: StagedMailFile[] = reminders.slice(0, MAX_MAIL_FILES).map((rem) => ({
        id: makeFileId(),
        name: rem.name,
        size: rem.size,
        file: null,
        state: "missing",
      }));
      commit(next, false);
    },
    [commit],
  );

  const uploadAll = useCallback(
    async (workspaceId: string): Promise<MailUploadResult> => {
      setError(null);
      setUploading(true);
      try {
        const result = await uploadStagedMailFiles(workspaceId, itemsRef.current, (updated) => {
          commit(updated, false);
        });
        if (!result.ok) {
          setError(result.error);
        }
        return result;
      } finally {
        setUploading(false);
      }
    },
    [commit],
  );

  const clearError = useCallback(() => setError(null), []);
  const reportError = useCallback((message: string) => setError(message), []);
  const hasMissing = items.some((item) => item.file === null && !item.uploadedId);

  return {
    items,
    error,
    uploading,
    hasMissing,
    addFiles,
    removeFile,
    clear,
    restoreReminders,
    uploadAll,
    clearError,
    reportError,
  };
}
