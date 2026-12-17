"use client";

import type { ReactNode } from "react";
import {
  CopyIcon,
  PlayIcon,
  ServerIcon,
  SparklesIcon,
  SquareSlashIcon,
  TerminalIcon,
} from "lucide-react";

import {
  PanelSections,
  PanelGroup,
  CardScroll,
  PanelSection,
} from "@/components/grove/card";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { TerminalBlock } from "@/components/elements/terminal-block";
import { runtimeLabel } from "@/components/grove/fleet/tokens";
import { workspaceRuntimeLabel } from "@/lib/grove/adapters/launch-flow";
import { HelpLabel } from "./help-hint";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  EmptyState,
  EmptyStateGreeting,
} from "@/components/elements/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import type {
  SessionControlView,
  SessionControlsView,
  WorkspaceStateView,
} from "@/lib/grove/api";
import { useInvokeControl, useSessionControls } from "@/lib/grove/hooks";
import { ArtifactControlsCard } from "./artifacts";
import { LifecycleActions } from "./lifecycle-actions";
import { SendKeysCard } from "./send-keys";
import { ShareCard } from "./share-card";

const CONTROL_FOCUS =
  "min-h-[24px] border focus-visible:border-ring focus-visible:ring-ring/50";

/**
 * Workspace verbs and the agent-session controls that the daemon reports.
 *
 * The first three cards are workspace concerns and remain useful around agents
 * that expose no control protocol. Commands, skills, and MCP enumeration are
 * session concerns, so their empty state is deliberately separate.
 */
export function ControlsTab({
  state,
  onKilled,
  canInterrupt,
}: {
  state: WorkspaceStateView;
  onKilled: () => void;
  canInterrupt: boolean;
}) {
  const workspaceId = state.id;
  const { data, isLoading } = useSessionControls(workspaceId);
  const invoke = useInvokeControl(workspaceId);

  const workspaceCards = (
    <>
      <SessionCard state={state} onKilled={onKilled} canInterrupt={canInterrupt} />
      <SendKeysCard workspaceId={workspaceId} status={state.status} native={state.native} />
      <ShareCard workspaceId={workspaceId} />
      <ArtifactControlsCard state={state} />
    </>
  );

  if (isLoading && !data) {
    return (
      <PanelSections data-testid="controls-tab">
        {workspaceCards}
        <Skeleton className="h-32" />
      </PanelSections>
    );
  }

  if (!data || !hasVisibleControl(data)) {
    return (
      <PanelSections data-testid="controls-tab">
        {workspaceCards}
        <div className="flex flex-1 items-center justify-center p-3">
          <EmptyState>
            <EmptyStateGreeting>
              This agent exposes no session controls.
            </EmptyStateGreeting>
          </EmptyState>
        </div>
      </PanelSections>
    );
  }

  return (
    <PanelSections data-testid="controls-tab">
      {workspaceCards}
      <ControlList
        icon={<SquareSlashIcon />}
        label="Commands"
        items={data.commands}
        pending={invoke.isPending}
        onRun={(name) => invoke.mutate(name)}
      />
      <ControlList
        icon={<SparklesIcon />}
        label="Skills"
        defaultOpen={false}
        items={data.skills}
        pending={invoke.isPending}
        onRun={(name) => invoke.mutate(name)}
      />
      {data.mcp_servers.length > 0 && (
        <PanelSection
          icon={<ServerIcon />}
          title="MCP servers"
          summary={`${data.mcp_servers.length} configured`}
        >
          <ul className="flex flex-wrap gap-1.5">
            {data.mcp_servers.map((server) => (
              <li key={server.name}>
                <Badge variant="outline" className="font-mono">
                  {server.name}
                </Badge>
              </li>
            ))}
          </ul>
        </PanelSection>
      )}
      {invoke.error && (
        <p role="status" className="px-1 text-xs text-destructive">
          {invoke.error.message}
        </p>
      )}
    </PanelSections>
  );
}

/** The session's verbs first, then how to reach it, then what it runs on. */
function SessionCard({
  state,
  onKilled,
  canInterrupt,
}: {
  state: WorkspaceStateView;
  onKilled: () => void;
  canInterrupt: boolean;
}) {
  return (
    <PanelSection
      icon={<TerminalIcon />}
      title="Session"
      summary={workspaceRuntimeLabel(state, runtimeLabel)}
      data-testid="session-card"
    >
      <SessionRegion
        label="Lifecycle"
        tooltip={state.native
          ? "Cancel the running turn, recover the agent without deleting workspace files, or permanently remove the workspace. Native sessions cannot be paused."
          : "Cancel the running turn, pause, resume, respawn, or permanently remove this workspace."}
      >
        <LifecycleActions state={state} onKilled={onKilled} canInterrupt={canInterrupt} />
      </SessionRegion>
      <SessionRegion
        label="Attach"
        tooltip={
          state.native
            ? "Use this command on the host. A native session attaches read-only: the pane is the protocol event stream, and steering goes through Grove."
            : "Use this command on the host. Containerized workspaces enter their own tmux session."
        }
      >
        <AttachCommand workspaceId={state.id} />
      </SessionRegion>
      <SessionRegion
        label="Runtime"
        tooltip="The environment, agent, and branch currently assigned to this workspace."
      >
        <span className="min-w-0 text-xs break-words text-content-secondary">
          {workspaceRuntimeLabel(state, runtimeLabel)} · {state.agent_name} · <span className="font-mono">{state.branch}</span>
        </span>
      </SessionRegion>
    </PanelSection>
  );
}

/** The exact CLI handoff, with no current-session prerequisite. */
export function AttachCommand({ workspaceId }: { workspaceId: string }) {
  const command = `grove attach ${workspaceId}`;
  return (
    <div className="min-w-0" data-testid="attach-command-card">
      <div className="flex min-w-0 items-start gap-2">
        <TerminalBlock
          command="attach"
          lines={[command]}
          visibleCount={1}
          done
          // This is a command to copy, not execution evidence. Suppress the
          // vendor's exit-status header and output-log minimum height.
          //
          // `break-all` is deliberately NOT here any more: at a full-width
          // measure the id fits, and a mid-token break is what turned one
          // command into four lines the moment the well was narrow. It wraps
          // at whitespace like the rest of the transcript, and the row scrolls
          // rather than clips if a future id outgrows even this width — a
          // command a reader cannot see in full is a command they cannot
          // retype, which is the whole point of §3's mono rule.
          className="min-w-0 max-w-none flex-1 [&>div:first-child]:hidden [&>div:last-child]:min-h-0 [&>div:last-child]:overflow-x-auto [&>div:last-child]:py-2 [&>div:last-child]:whitespace-pre"
          data-testid="attach-command"
        />
        <TooltipIconButton
          variant="ghost"
          tooltip="Copy attach command"
          aria-label="Copy attach command"
          className="size-6 shrink-0"
          onClick={() => {
            void navigator.clipboard.writeText(command);
          }}
        >
          <CopyIcon aria-hidden />
        </TooltipIconButton>
      </div>
    </div>
  );
}

/** Session facts get distinct cells so their verbs do not read as one sentence. */
function SessionRegion({
  label,
  tooltip,
  children,
}: {
  label: string;
  tooltip: string;
  children: ReactNode;
}) {
  return (
    <PanelGroup>
      <HelpLabel label={label} tooltip={tooltip} />
      {children}
    </PanelGroup>
  );
}

function ControlList({
  icon,
  label,
  defaultOpen,
  items,
  pending,
  onRun,
}: {
  icon: ReactNode;
  label: string;
  defaultOpen?: boolean;
  items: readonly SessionControlView[];
  pending: boolean;
  onRun: (name: string) => void;
}) {
  if (items.length === 0) return null;
  return (
    <PanelSection
      icon={icon}
      title={label}
      summary={`${items.length} available`}
      defaultOpen={defaultOpen}
    >
      <CardScroll>
        <ul className="flex flex-col divide-y divide-border">
          {items.map((item) => (
            <li
              key={`${item.scope}:${item.name}`}
              className="flex min-w-0 items-center gap-3 py-2"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate font-mono text-xs text-content-primary">
                  /{item.name}
                </p>
                {item.detail && (
                  <p
                    className="truncate text-xs text-content-tertiary"
                    title={item.detail}
                  >
                    {item.detail}
                  </p>
                )}
              </div>
              <Button
                size="xs"
                variant="ghost"
                className={CONTROL_FOCUS}
                disabled={pending}
                onClick={() => onRun(item.name)}
                aria-label={`Run ${item.name}`}
              >
                <PlayIcon aria-hidden />
                Run
              </Button>
            </li>
          ))}
        </ul>
      </CardScroll>
    </PanelSection>
  );
}

function hasVisibleControl(controls: SessionControlsView): boolean {
  return (
    controls.commands.length > 0 ||
    controls.skills.length > 0 ||
    controls.mcp_servers.length > 0
  );
}
