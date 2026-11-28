"use client";

import type { ReactNode } from "react";

import { Progress } from "@/components/ui/progress";
import { Separator } from "@/components/ui/separator";
import { AgentMark } from "@/components/grove/agent-mark";
import { duration } from "@/components/grove/duration";
import { daySeparatorLabel, relativeTime, useNow } from "@/components/grove/relative-time";
import { lastTranscriptIso } from "@/lib/grove/adapters";
import { formatContextWindow } from "@/lib/grove/adapters/context";
import { baseBranchOf } from "@/lib/grove/adapters/branch";
import type { WorkspaceActivityView } from "@/lib/grove/api";
import { cn } from "@/lib/utils";
import { nativeFacts, rollupFormula, sessionClocks, ticketRollup } from "../workspace/selectors";
import { agentStateOf } from "./filter";
import {
  agentGlyph,
  agentLabel,
  PHASE_BLOCKED_ICON,
  phaseGlyph,
  phaseLabel,
  phaseTone,
  railTextTone,
  railTone,
} from "./tokens";

const USD = new Intl.NumberFormat(undefined, {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
});
const NOT_REPORTED = "Not reported";

/** One label/value row; the stylesheet owns the two columns every row shares. */
function Field({ label, children }: { label: string; children: ReactNode }): ReactNode {
  return (
    <div className="session-overview-field">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** An instant as a calendar label, plus its age once the client clock is known. */
function Stamp({ iso, now }: { iso: string; now: number | null }): ReactNode {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return iso;
  return (
    <span className="session-overview-mark">
      <time dateTime={iso}>{daySeparatorLabel(at, now)}</time>
      {now === null ? null : (
        <span className="session-overview-count">{relativeTime(iso, now)}</span>
      )}
    </span>
  );
}

/** A phase is text and a mark, never an action or a tracker state. */
function Phase({
  phase,
  blocked,
}: {
  phase: NonNullable<WorkspaceActivityView["phase"]>["phase"];
  blocked: boolean;
}): ReactNode {
  const Icon = blocked ? PHASE_BLOCKED_ICON : phaseGlyph(phase);
  return (
    <span
      className={cn(
        "session-overview-mark",
        railTextTone(phaseTone({ phase, blocked })),
      )}
    >
      <Icon aria-hidden className="size-3 shrink-0" />
      {phaseLabel(phase)}
      {blocked ? " · Blocked" : null}
    </span>
  );
}

/** A no-scroll preview over the existing fleet snapshot; full reads belong to Info. */
export function SessionOverview({
  workspace,
  project,
  unread = false,
}: {
  workspace: WorkspaceActivityView;
  /** The repository's name; a pinned row sits outside its project's group, so the overview names it. */
  project?: string;
  unread?: boolean;
}): ReactNode {
  const { state, phase } = workspace;
  const primary = workspace.sessions[0]?.activity;
  const clocks = sessionClocks(workspace);
  const native = nativeFacts(workspace);
  const context = primary?.context
    ? formatContextWindow(primary.context.used, primary.context.size)
    : null;
  const agent = agentStateOf(workspace);
  const AgentIcon = agentGlyph(agent);
  const refs = state.ticket_refs;
  const rollup = ticketRollup(refs, phase);
  const branch = workspace.branch || state.branch;
  const baseBranch = baseBranchOf({ branch, base_branch: state.base_branch });
  const fleet = workspace.fleet;
  const now = useNow();
  const updatedIso = lastTranscriptIso(workspace);
  const time = (value: number | null | undefined): string =>
    value == null ? NOT_REPORTED : duration(value);

  return (
    <div className="session-overview" data-testid="session-overview">
      <section aria-label="Session status">
        <h3 className="session-overview-heading">Session</h3>
        <dl className="session-overview-fields">
          <Field label="Status">
            <span
              className={cn(
                "session-overview-mark",
                // Red only where the row's dot is red; see `railTone`.
                railTone(agent, phase) === "attention" && railTextTone("attention"),
              )}
            >
              <AgentIcon aria-hidden className="size-3 shrink-0" />
              {agentLabel(agent)}
              {unread ? (
                <span className="session-overview-count">· Unread</span>
              ) : null}
            </span>
          </Field>
          <Field label="Phase">
            {phase ? (
              <Phase phase={phase.phase} blocked={phase.blocked} />
            ) : (
              NOT_REPORTED
            )}
          </Field>
          <Field label="Note">
            <span className="session-overview-note">
              {phase?.note?.trim() || "No phase note reported"}
            </span>
          </Field>
          <Field label="Agent">
            <span className="session-overview-mark">
              <AgentMark agentName={state.agent_name} className="size-3 shrink-0" />
              <span className="session-overview-name">{state.agent_name}</span>
            </span>
          </Field>
          <Field label="Model">
            <span className="session-overview-name">
              {primary?.model || NOT_REPORTED}
            </span>
          </Field>
          <Field label="Created">
            <Stamp iso={state.created_at} now={now} />
          </Field>
          <Field label="Updated">
            {updatedIso ? <Stamp iso={updatedIso} now={now} /> : "No transcript update yet"}
          </Field>
        </dl>
      </section>
      <Separator />
      <section aria-label="Usage">
        <h3 className="session-overview-heading">Usage</h3>
        <dl className="session-overview-fields">
          <Field label="Clock">{time(clocks?.active_ms)}</Field>
          <Field label="Cost">
            {native?.cost_usd == null
              ? NOT_REPORTED
              : USD.format(native.cost_usd)}
          </Field>
          <Field label="Context">
            {context
              ? `${context.percent}% · ${context.used} of ${context.size} tokens`
              : primary?.context_unavailable_reason === "stale_native_worker"
                ? "Unavailable · worker needs respawn"
                : NOT_REPORTED}
          </Field>
          <Field label="Subagents">
            {fleet
              ? `${fleet.active} of ${fleet.total} active`
              : primary
                ? `${primary.active_subagents} active`
                : NOT_REPORTED}
          </Field>
        </dl>
      </section>
      <Separator />
      <section aria-label="Attached tickets">
        <h3 className="session-overview-heading">Tickets</h3>
        {rollup ? (
          <dl className="session-overview-fields">
            <Field label="Progress">
              <span className="session-overview-progress">
                <Progress
                  value={Math.min(100, rollup.fraction * 100)}
                  aria-label="Average ticket phase progress"
                  aria-valuenow={rollup.fraction * 100}
                />
                <span
                  className="shrink-0 underline decoration-dashed underline-offset-2"
                  aria-description={rollupFormula(rollup)}
                >
                  {Math.round(rollup.fraction * 100)}%
                </span>
                <span className="session-overview-count">
                  {refs.length} {refs.length === 1 ? "ticket" : "tickets"}
                </span>
              </span>
            </Field>
            <Field label="Done">
              {rollup.done} of {rollup.total} at handoff · {rollup.unreported}{" "}
              unreported · {rollup.blocked} blocked
            </Field>
          </dl>
        ) : (
          <p className="session-overview-caption">No tickets attached</p>
        )}
      </section>
      <Separator />
      <section aria-label="Worktree">
        <h3 className="session-overview-heading">Worktree</h3>
        <dl className="session-overview-fields">
          {project ? (
            <Field label="Project">
              <span className="session-overview-name">{project}</span>
            </Field>
          ) : null}
          <Field label="Branch">
            <code>{branch}</code>
          </Field>
          <Field label="Base">
            {baseBranch ? <code>{baseBranch}</code> : "No separate base"}
          </Field>
          <Field label="Changes">
            {workspace.dirty_files} uncommitted
            {baseBranch
              ? ` · ${workspace.base_ahead} ahead · ${workspace.base_behind} behind`
              : ""}
          </Field>
        </dl>
      </section>
    </div>
  );
}
