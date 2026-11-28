"use client";

import { useState } from "react";
import { BanIcon, PauseIcon, PlayIcon, RotateCwIcon, Trash2Icon } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { WorkspaceStateView } from "@/lib/grove/api";
import { useInterrupt, useWorkspaceActions } from "@/lib/grove/hooks";
import { cn } from "@/lib/utils";
import { KillDialog } from "./kill-dialog";
import { availableActions, type LifecycleAction } from "./selectors";

/**
 * Cancel turn · pause · resume · respawn · kill.
 *
 * Cancel turn leads because it is the mildest verb here: it stops the turn
 * through the provider's own cancellation channel and leaves the session up.
 *
 * The buttons offered mirror the engine's own gate so the surface reads
 * honestly, but the engine remains the real one: a stale snapshot offering an
 * illegal verb just surfaces the daemon's typed refusal. Native recovery needs
 * confirmation because a stuck-looking process may still have work in flight.
 */
export function LifecycleActions({
  state,
  onKilled,
  canInterrupt = false,
}: {
  state: WorkspaceStateView;
  onKilled: () => void;
  canInterrupt?: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const [recovering, setRecovering] = useState(false);
  const verbs = useWorkspaceActions(state.id);
  const interrupt = useInterrupt(state.id);
  const actions = availableActions(state);
  const pending =
    verbs.pause.isPending || verbs.resume.isPending || verbs.respawn.isPending;
  const failure =
    interrupt.error ??
    verbs.pause.error ??
    verbs.resume.error ??
    verbs.respawn.error ??
    verbs.kill.error;

  const run: Record<LifecycleAction, () => void> = {
    pause: () => verbs.pause.mutate(),
    resume: () => verbs.resume.mutate(),
    respawn: () => state.native ? setRecovering(true) : verbs.respawn.mutate(),
    kill: () => setConfirming(true),
  };

  return (
    <div className="flex flex-col gap-2" data-testid="lifecycle-actions">
      <div className="flex flex-wrap items-center gap-2">
        {canInterrupt && (
          <Button
            size="xs"
            variant="outline"
            className="min-h-[24px] border focus-visible:border-ring focus-visible:ring-ring/50"
            disabled={interrupt.isPending}
            onClick={() => interrupt.mutate()}
            data-testid="chat-interrupt"
          >
            <BanIcon aria-hidden />
            Cancel turn
          </Button>
        )}
        {actions.map((action) => (
          <Button
            key={action}
            size="xs"
            // One outline family; Kill is marked by its colour and its
            // confirmation, not by outweighing every verb beside it.
            variant="outline"
            className={cn(
              "min-h-[24px] border focus-visible:border-ring focus-visible:ring-ring/50",
              action === "kill" && "text-destructive hover:text-destructive",
            )}
            disabled={pending}
            onClick={run[action]}
            data-testid={`lifecycle-${action}`}
          >
            {ICONS[action]}
            {LABELS[action]}
          </Button>
        ))}
      </div>
      {state.native && actions.includes("respawn") && (
        <p className="text-xs text-content-tertiary">{NATIVE_RECOVERY_DESCRIPTION}</p>
      )}
      {failure ? (
        <p role="status" className="text-xs text-destructive">
          {failure.message}
        </p>
      ) : interrupt.isPending || interrupt.isSuccess ? (
        <p role="status" className="text-xs text-content-tertiary">
          {interrupt.isPending ? "Sending cancellation…" : "Cancellation request delivered."}
        </p>
      ) : null}
      <Dialog open={recovering} onOpenChange={setRecovering}>
        <DialogContent data-testid="respawn-dialog">
          <DialogHeader>
            <DialogTitle>Respawn {state.title}?</DialogTitle>
            <DialogDescription>{NATIVE_RECOVERY_DESCRIPTION}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRecovering(false)} disabled={pending}>
              Cancel
            </Button>
            <Button
              disabled={pending}
              onClick={() => verbs.respawn.mutate(undefined, { onSuccess: () => setRecovering(false) })}
              data-testid="respawn-confirm"
            >
              Respawn agent
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <KillDialog
        state={state}
        open={confirming}
        onOpenChange={setConfirming}
        pending={verbs.kill.isPending}
        // The peek 404s the moment the worktree is gone, so leaving the page is
        // part of the verb rather than something the re-fetch can discover.
        onConfirm={(deleteBranch) =>
          verbs.kill.mutate({ deleteBranch }, { onSuccess: onKilled })
        }
      />
    </div>
  );
}

const NATIVE_RECOVERY_DESCRIPTION =
  "Respawn restarts the agent, keeps your files and branch, and attempts to continue the saved conversation. In-flight work is interrupted.";

const LABELS: Record<LifecycleAction, string> = {
  pause: "Pause",
  resume: "Resume",
  respawn: "Respawn",
  kill: "Kill",
};

const ICONS: Record<LifecycleAction, React.ReactNode> = {
  pause: <PauseIcon aria-hidden />,
  resume: <PlayIcon aria-hidden />,
  respawn: <RotateCwIcon aria-hidden />,
  kill: <Trash2Icon aria-hidden />,
};
