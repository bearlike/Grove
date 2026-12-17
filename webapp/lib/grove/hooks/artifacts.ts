"use client";

import { useEffect, useState } from "react";
import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query";

import type { ArtifactAttachRequest, ArtifactBytes, WorkspaceStateView } from "@/lib/grove/api";
import { groveClient } from "./client";
import { groveKeys } from "./keys";

/** How often an open, visible viewer asks whether its file changed. */
const ARTIFACT_POLL_MS = 3000;

/**
 * One file artifact's bytes, fetched when a viewer opens.
 *
 * An artifact is a pointer to a file the agent keeps editing, so nothing is
 * cached across opens: every mount reads the file as it is now.
 *
 * Every read after the first is conditional on the version already held. An
 * unchanged file answers 304 and the same `Blob` is returned, so the viewer
 * neither re-renders nor loses the reader's place. That is what makes `live`
 * cheap: one `stat` on the daemon per poll, and none while the tab is hidden.
 *
 * @param workspaceId The workspace the artifact is attached to.
 * @param artifactId The artifact to read, or `null` while no viewer is open.
 * @param live Poll for a newer version while the viewer is open and visible.
 */
export function useArtifactContent(
  workspaceId: string,
  artifactId: string | null,
  live = false,
): UseQueryResult<Blob> {
  const queryClient = useQueryClient();
  const queryKey = groveKeys.artifactContent(workspaceId, artifactId ?? "");
  return useQuery({
    queryKey,
    queryFn: async (): Promise<ArtifactBytes> => {
      const held = queryClient.getQueryData<ArtifactBytes>(queryKey);
      const fresh = await groveClient.getArtifactContent(workspaceId, artifactId ?? "", held?.version);
      // `null` is a 304, which is only ever sent in answer to `held`'s version.
      return fresh ?? held!;
    },
    select: (bytes) => bytes.blob,
    enabled: artifactId !== null,
    // Without a version there is nothing to make a poll conditional on, and an
    // unconditional one would reload the document every interval.
    refetchInterval: (query) => (live && query.state.data?.version ? ARTIFACT_POLL_MS : false),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

/**
 * When each file artifact's file last changed, by artifact id.
 *
 * The rows themselves come from the workspace record, so this only adds a
 * time to them and a failed read shows none. The key sits under the
 * workspace's, so the stream edges that follow an agent's work re-read it.
 *
 * @param workspaceId The workspace whose artifacts are on screen.
 * @returns A map with an entry for every file whose time could be read.
 */
export function useArtifactTimes(workspaceId: string): ReadonlyMap<string, string> {
  const times = useQuery({
    queryKey: groveKeys.artifacts(workspaceId),
    queryFn: () => groveClient.listArtifacts(workspaceId),
    select: (views) =>
      new Map(views.flatMap((view) => (view.modified_at ? [[view.id, view.modified_at] as const] : []))),
    retry: false,
  });
  return times.data ?? NO_TIMES;
}

const NO_TIMES: ReadonlyMap<string, string> = new Map();

const AUTO_REFRESH_KEY = "grove.artifact.auto-refresh";

/**
 * Whether an open artifact follows its file, remembered across viewers and reloads.
 *
 * Off until a person turns it on: a document that reloads under a reader is a
 * surprise they should have asked for. The stored value is read in an effect,
 * so the server's HTML and the first client paint agree.
 *
 * @returns The current choice and its setter.
 */
export function useArtifactAutoRefresh(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(false);
  useEffect(() => {
    try {
      setOn(window.localStorage.getItem(AUTO_REFRESH_KEY) === "true");
    } catch {
      // A disabled store reads as "never chosen".
    }
  }, []);
  const choose = (next: boolean): void => {
    setOn(next);
    try {
      window.localStorage.setItem(AUTO_REFRESH_KEY, String(next));
    } catch {
      // Best effort: the choice still holds for this viewer.
    }
  };
  return [on, choose];
}

/** A sent message attachment's bytes, read when its card is opened. */
export function useAttachmentContent(
  workspaceId: string,
  attachmentId: string | null,
): UseQueryResult<Blob> {
  return useQuery({
    queryKey: [...groveKeys.artifactContent(workspaceId, attachmentId ?? ""), "attachment"],
    queryFn: () => groveClient.getAttachmentContent(workspaceId, attachmentId ?? ""),
    enabled: attachmentId !== null,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

/** Both verbs change the workspace record, so both re-read it the same way. */
function useArtifactMutation<T>(
  run: (input: T) => Promise<WorkspaceStateView>,
): UseMutationResult<WorkspaceStateView, Error, T> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: run,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: groveKeys.workspaces });
      void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
    },
  });
}

/** Attach a file path or a link. A refused target surfaces the daemon's typed error. */
export function useAttachArtifact(
  workspaceId: string,
): UseMutationResult<WorkspaceStateView, Error, ArtifactAttachRequest> {
  return useArtifactMutation((request: ArtifactAttachRequest) =>
    groveClient.attachArtifact(workspaceId, request),
  );
}

/** Pin an artifact to the top of the list, or unpin it. It stays attached either way. */
export function useSetArtifactPin(
  workspaceId: string,
): UseMutationResult<WorkspaceStateView, Error, { id: string; pinned: boolean }> {
  return useArtifactMutation(({ id, pinned }: { id: string; pinned: boolean }) =>
    groveClient.setArtifactPin(workspaceId, id, pinned),
  );
}

/** Detach by artifact id. `deleteFile` also deletes a file artifact's file from disk. */
export function useDetachArtifact(
  workspaceId: string,
): UseMutationResult<WorkspaceStateView, Error, { id: string; deleteFile?: boolean }> {
  return useArtifactMutation(({ id, deleteFile }: { id: string; deleteFile?: boolean }) =>
    groveClient.detachArtifact(workspaceId, id, deleteFile),
  );
}
