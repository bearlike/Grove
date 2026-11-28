"use client";

import { useCallback } from "react";
import {
  useMutation,
  useQueryClient,
  type QueryClient,
  type UseMutationResult,
} from "@tanstack/react-query";

import { repoKey, type RepoRef } from "@/lib/grove/api";
import type { components } from "@/lib/grove/api/types.gen";
import type {
  CreateWorkspaceRequest,
  QuestionAnswerItem,
  UpdateWorkspaceRequest,
  WorkspaceQueueView,
  WorkspaceStateView,
} from "@/lib/grove/api";
import { groveClient } from "./client";
import { groveKeys } from "./keys";

/**
 * Write hooks over the daemon.
 *
 * Engine lifecycle semantics are never re-implemented here: a verb the engine
 * would refuse simply surfaces its typed `GroveProtocolError`. These hooks only
 * fire the request and decide what to re-read afterwards.
 *
 * No optimistic update for lifecycle — the re-fetch is the source of truth, and
 * a workspace that half-transitions is exactly the case a guessed state hides.
 * Steering is the one exception (see `useSendMessage`), because a prompt that
 * vanishes for a poll interval reads as a dropped message.
 */

/** Everything that changes when a workspace's lifecycle moves. */
function invalidateWorkspace(queryClient: QueryClient, id: string): void {
  void queryClient.invalidateQueries({ queryKey: groveKeys.workspaces });
  void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
  void queryClient.invalidateQueries({ queryKey: groveKeys.workspace(id) });
}

export interface WorkspaceActions {
  pause: UseMutationResult<
    WorkspaceStateView,
    Error,
    { force?: boolean } | void
  >;
  resume: UseMutationResult<WorkspaceStateView, Error, void>;
  respawn: UseMutationResult<WorkspaceStateView, Error, void>;
  /** Resolves to the NEW workspace, not this one. `agentName` forks onto another agent. */
  fork: UseMutationResult<WorkspaceStateView, Error, { agentName: string } | void>;
  kill: UseMutationResult<void, Error, { deleteBranch: boolean | null }>;
}

/**
 * The lifecycle verbs, bundled because they refresh identically.
 *
 * `kill`'s `deleteBranch` is required and nullable rather than defaulted: null
 * means "let the engine resolve it from branch provenance", which is a
 * different decision from an explicit false, and the caller must have made one.
 */
export function useWorkspaceActions(id: string): WorkspaceActions {
  const queryClient = useQueryClient();
  const settle = useCallback(
    () => invalidateWorkspace(queryClient, id),
    [queryClient, id],
  );

  return {
    pause: useMutation({
      mutationFn: (options: { force?: boolean } | void) =>
        groveClient.pauseWorkspace(id, options?.force ?? false),
      onSuccess: settle,
    }),
    resume: useMutation({
      mutationFn: () => groveClient.resumeWorkspace(id),
      onSuccess: settle,
    }),
    respawn: useMutation({
      mutationFn: () => groveClient.respawnWorkspace(id),
      onSuccess: settle,
    }),
    fork: useMutation({
      mutationFn: (target: { agentName: string } | void) =>
        groveClient.forkWorkspace(id, target?.agentName),
      onSuccess: settle,
    }),
    kill: useMutation({
      mutationFn: ({ deleteBranch }: { deleteBranch: boolean | null }) =>
        groveClient.killWorkspace(id, deleteBranch),
      onSuccess: settle,
    }),
  };
}

export type BulkVerb = "pause" | "resume" | "kill";

export interface BulkOutcome {
  readonly verb: BulkVerb;
  readonly succeeded: readonly string[];
  readonly failed: readonly { readonly id: string; readonly error: Error }[];
}

/**
 * One lifecycle verb over many workspaces, settled per id.
 *
 * The requests fan out together and the outcome names every id that failed
 * rather than throwing on the first: a fleet-wide pause that stopped at
 * workspace three would leave the reader counting which rows it reached. A
 * partial failure is therefore a RESOLVED mutation whose `failed` list is
 * non-empty, and the caller states both halves. The global error toast is
 * opted out for that reason — it would announce one id's message for a batch.
 *
 * `kill` sends `deleteBranch: null` so the engine resolves each workspace's
 * branch from its own provenance, the same answer the single-workspace dialog
 * opens on. A bulk verb never asks a per-row question.
 */
export function useBulkWorkspaceActions(): UseMutationResult<
  BulkOutcome,
  Error,
  { verb: BulkVerb; ids: readonly string[] }
> {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { toast: false },
    mutationFn: async ({ verb, ids }) => {
      const call = (id: string): Promise<unknown> =>
        verb === "pause"
          ? groveClient.pauseWorkspace(id, false)
          : verb === "resume"
            ? groveClient.resumeWorkspace(id)
            : groveClient.killWorkspace(id, null);
      const settled = await Promise.allSettled(ids.map(call));
      const succeeded: string[] = [];
      const failed: { id: string; error: Error }[] = [];
      settled.forEach((result, index) => {
        const id = ids[index]!;
        if (result.status === "fulfilled") succeeded.push(id);
        else failed.push({ id, error: result.reason instanceof Error ? result.reason : new Error(String(result.reason)) });
      });
      return { verb, succeeded, failed };
    },
    onSuccess: ({ succeeded }) => {
      for (const id of succeeded) invalidateWorkspace(queryClient, id);
    },
  });
}

export function useCreateWorkspace(): UseMutationResult<
  WorkspaceStateView,
  Error,
  CreateWorkspaceRequest
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (request: CreateWorkspaceRequest) =>
      groveClient.createWorkspace(request),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: groveKeys.workspaces });
      void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
    },
  });
}

/** Update workspace metadata and refresh every read that carries its title. */
export function useUpdateWorkspace(
  id: string,
): UseMutationResult<WorkspaceStateView, Error, UpdateWorkspaceRequest> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (request: UpdateWorkspaceRequest) =>
      groveClient.updateWorkspace(id, request),
    onSuccess: () => invalidateWorkspace(queryClient, id),
  });
}

type SharePolicyView = components["schemas"]["SharePolicyView"];
type SharePolicyUpdateRequest = components["schemas"]["SharePolicyUpdateRequest"];
type SendKey = components["schemas"]["SendKey"];

/** Replace a project's complete share policy, including its passcode state. */
export function useSaveSharePolicy(
  repo: RepoRef,
): UseMutationResult<SharePolicyView, Error, SharePolicyUpdateRequest> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (policy: SharePolicyUpdateRequest) =>
      groveClient.saveSharePolicy(repo, policy),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: groveKeys.sharePolicy(repoKey(repo)),
      });
    },
  });
}

/**
 * Re-point a workspace at a different agent session.
 *
 * Never read the pinned id back off the response body — invalidate the activity
 * snapshot and let the engine's own ordering (which places the pinned session
 * first) be the answer, or the pin silently un-pins on the next load.
 */
export function useRemapSession(
  id: string,
): UseMutationResult<WorkspaceStateView, Error, string> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (sessionRef: string) =>
      groveClient.remapSession(id, sessionRef),
    onSuccess: () => {
      invalidateWorkspace(queryClient, id);
      void queryClient.invalidateQueries({ queryKey: groveKeys.sessions(id) });
    },
  });
}

/**
 * Steer a running agent with a follow-up prompt.
 *
 * FIXED BUG: this used to optimistically append the prompt as a new transcript
 * turn. That target deletes itself the moment the agent is busy — the refetch
 * this triggers asks the daemon for `after_turn = held.length - 1` while the
 * server still holds `held.length` turns, `mergeTurns` computes a window of
 * zero new turns, and the merge falls back to `held.slice(0, N)` with N turns,
 * silently dropping the optimistic one. The message flashed and vanished, and
 * whether you saw it at all depended only on how busy the agent happened to be.
 *
 * The honest optimistic target is the QUEUE, not the transcript: a message sent
 * to a busy agent genuinely is queued by the harness, and that is what the
 * queue card (`QueuePanel`) now shows. Nothing is appended when the queue has
 * never been fetched (nothing cached to append to) or the harness's queue is
 * one Grove cannot see (`supported: false`) — in both cases there is no honest
 * optimistic row to draw, and the settle-time invalidation is what corrects an
 * agent that was actually idle and processed the message immediately instead of
 * queueing it.
 */
export interface SendMessageInput {
  text: string;
  /**
   * Attachment IDS from `uploadAttachment`, never paths.
   *
   * The engine appends the block naming each file and resolves the path the
   * agent reads it at; a path chosen here would be a host path a containerized
   * agent cannot open.
   */
  attachments?: string[];
}

export function useSendMessage(
  workspaceId: string,
): UseMutationResult<void, Error, SendMessageInput, WorkspaceQueueView | undefined> {
  const queryClient = useQueryClient();
  const key = groveKeys.queue(workspaceId);

  return useMutation({
    mutationFn: ({ text, attachments }: SendMessageInput) =>
      groveClient.sendMessage(workspaceId, text, attachments ?? []),
    onMutate: async ({ text }: SendMessageInput) => {
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<WorkspaceQueueView>(key);
      // The optimistic row is the TEXT the user typed. The daemon's own
      // attachment block is appended engine-side, so guessing it here would put
      // a queue row on screen that never matches what comes back.
      const next = withOptimisticSend(previous, text, new Date().toISOString());
      if (next) queryClient.setQueryData<WorkspaceQueueView>(key, next);
      return previous;
    },
    onError: (_error, _input, previous) => {
      if (previous) queryClient.setQueryData(key, previous);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
    },
  });
}

/**
 * The queue cache after optimistically appending one just-sent message.
 *
 * Pulled out as a plain function of its arguments so the actual decision here
 * — append only when there is a cached queue AND it is one the harness lets
 * Grove see — is exercisable without a query client or a DOM, the same reason
 * the pure adapters in `lib/grove/adapters` hold no React. Returns the
 * argument unchanged (including `undefined`) rather than `null` when there is
 * nothing honest to draw, so a caller can tell "no optimistic row" from "wrote
 * one" by identity.
 */
export function withOptimisticSend(
  previous: WorkspaceQueueView | undefined,
  text: string,
  sentAt: string,
): WorkspaceQueueView | undefined {
  if (!previous?.supported) return previous;
  return {
    ...previous,
    messages: [
      ...previous.messages,
      { text, sent_at: sentAt, position: previous.messages.length },
    ],
  };
}

/** Interrupt a working agent. A 409 means it was already idle. */
export function useInterrupt(
  workspaceId: string,
): UseMutationResult<void, Error, void> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => groveClient.interrupt(workspaceId),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
    },
  });
}

/** Deliver one named key to a workspace pane; the daemon owns capability checks. */
export function useSendKey(
  workspaceId: string,
): UseMutationResult<void, Error, SendKey> {
  return useMutation({
    mutationFn: (key: SendKey) => groveClient.sendKey(workspaceId, key),
  });
}

export interface AnswerQuestionInput {
  sessionId: string;
  /** The batch's `group_id` — one ask is answered atomically, never per question. */
  toolUseId: string;
  answers: QuestionAnswerItem[];
}

/**
 * Answer a live question batch.
 *
 * A 409 means the question resolved in the terminal first: show the refusal,
 * degrade the card to read-only, and let the stream confirm.
 */
export function useAnswerQuestion(
  workspaceId: string,
): UseMutationResult<void, Error, AnswerQuestionInput> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ sessionId, toolUseId, answers }: AnswerQuestionInput) =>
      groveClient.answerQuestion(workspaceId, sessionId, toolUseId, answers),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
    },
  });
}

/** Fire a slash command or skill into the running session. */
export function useInvokeControl(
  workspaceId: string,
): UseMutationResult<void, Error, string> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => groveClient.invokeControl(workspaceId, name),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: groveKeys.activity });
    },
  });
}

/** Change the running native session's reasoning effort. Unlike the model id the
 * level is validated by the engine against the agent's list, so a refusal here
 * is real; a success only means the request reached the session's owner. */
export function useSwitchEffort(
  workspaceId: string,
): UseMutationResult<void, Error, string> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (effort: string) => groveClient.switchEffort(workspaceId, effort),
    onSettled: () => {
      void queryClient.invalidateQueries({
        queryKey: groveKeys.controls(workspaceId),
      });
    },
  });
}

/** Switch the running session's model. Grove forwards the id verbatim and never
 * interprets it — the catalog is a hint, never a closed set. */
export function useSwitchModel(
  workspaceId: string,
): UseMutationResult<void, Error, string> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (model: string) => groveClient.switchModel(workspaceId, model),
    onSettled: () => {
      void queryClient.invalidateQueries({
        queryKey: groveKeys.controls(workspaceId),
      });
    },
  });
}
