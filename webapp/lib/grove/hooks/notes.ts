"use client";

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query";
import { toast } from "sonner";

import type { NoteView } from "@/lib/grove/api";
import { groveClient } from "./client";
import { groveKeys } from "./keys";

/**
 * Read the workspace's notes from the daemon.
 *
 * @param workspaceId The workspace whose notes to read.
 */
export function useNotes(workspaceId: string): UseQueryResult<NoteView[]> {
  return useQuery({
    queryKey: groveKeys.notes(workspaceId),
    queryFn: ({ signal }) => groveClient.listNotes(workspaceId, signal),
  });
}

/**
 * Read one note attachment's raw bytes when its viewer opens.
 *
 * @param workspaceId The workspace the note belongs to.
 * @param noteId The note holding the file, or null while no viewer is open.
 * @param fileId The attached file id, or null while no viewer is open.
 */
export function useNoteFileContent(
  workspaceId: string,
  noteId: string | null,
  fileId: string | null,
): UseQueryResult<Blob> {
  return useQuery({
    queryKey: groveKeys.noteFile(workspaceId, noteId ?? "", fileId ?? ""),
    queryFn: () => groveClient.getNoteFile(workspaceId, noteId ?? "", fileId ?? ""),
    enabled: noteId !== null && fileId !== null,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

/** Every note write answers the workspace's full list, so each replaces the cache on success. */
function useNoteMutation<T>(
  workspaceId: string,
  run: (input: T) => Promise<NoteView[]>,
): UseMutationResult<NoteView[], Error, T> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: run,
    onSuccess: (notes) => queryClient.setQueryData(groveKeys.notes(workspaceId), notes),
    onError: (error) => toast.error("Could not update note", { description: error.message }),
  });
}

/**
 * Create a note when `noteId` is null, or save edits to an existing note.
 *
 * @param workspaceId The workspace the note belongs to.
 */
export function useSaveNote(
  workspaceId: string,
): UseMutationResult<NoteView[], Error, { noteId: string | null; body: string }> {
  return useNoteMutation(workspaceId, ({ noteId, body }) =>
    groveClient.saveNote(workspaceId, noteId, body),
  );
}

/**
 * Delete one note and its attached files by note id.
 *
 * @param workspaceId The workspace the note belongs to.
 */
export function useDeleteNote(workspaceId: string): UseMutationResult<NoteView[], Error, string> {
  return useNoteMutation(workspaceId, (noteId) => groveClient.deleteNote(workspaceId, noteId));
}

/**
 * Upload and attach a file to an existing note.
 *
 * @param workspaceId The workspace the note belongs to.
 */
export function useAttachNoteFile(
  workspaceId: string,
): UseMutationResult<NoteView[], Error, { noteId: string; file: File }> {
  return useNoteMutation(workspaceId, ({ noteId, file }) =>
    groveClient.attachNoteFile(workspaceId, noteId, file),
  );
}

/**
 * Detach and remove one file from a note.
 *
 * @param workspaceId The workspace the note belongs to.
 */
export function useDetachNoteFile(
  workspaceId: string,
): UseMutationResult<NoteView[], Error, { noteId: string; fileId: string }> {
  return useNoteMutation(workspaceId, ({ noteId, fileId }) =>
    groveClient.detachNoteFile(workspaceId, noteId, fileId),
  );
}
