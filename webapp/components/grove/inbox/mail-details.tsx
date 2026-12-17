"use client";

import type { ReactNode } from "react";
import { CircleCheckIcon, CircleHelpIcon, CopyIcon, XIcon } from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { AgentMark } from "@/components/grove/agent-mark";
import { PaneToggleSlot } from "@/components/grove/shell/pane-toggle";
import {
  openQuestionMessage,
  pairAnswersWithQuestions,
  questionLetterFor,
  type MailRecipient,
} from "@/lib/grove/adapters/inbox";
import type { InboxMessageView, MailboxFile } from "@/lib/grove/api";
import { AttachmentFooter } from "./attachment-footer";

/** Every section is a title row, its rows, then the next section's hairline. */
function Section({ title, count, children }: {
  title: string;
  count?: number;
  children: ReactNode;
}) {
  return (
    <section className="mail-details-section" aria-label={title}>
      <h3 className="mail-details-title text-sm font-medium text-content-primary">
        {title}
        {count ? <span className="text-xs font-normal text-content-tertiary tabular-nums">{count}</span> : null}
      </h3>
      {children}
    </section>
  );
}

function Property({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="mail-details-row text-sm">
      <dt>{label}</dt>
      <dd className="text-content-primary">{children}</dd>
    </div>
  );
}

/**
 * What a conversation holds, in the order a person needs it: decisions, files,
 * then the session and agent behind them. Docked to the reader's right edge.
 *
 * Args:
 *   messages: Letters in the thread, oldest first.
 *   recipient: The workspace this conversation is with.
 *   toggleRoom: Leave the shell's pane toggle its corner of this band.
 *   onOpenFile: Open a file in Grove's viewer.
 *   onJumpToMessage: Reveal one letter and scroll to it.
 *   onClose: Hide the panel. This is its only close control.
 */
export function MailDetails({ messages, recipient, toggleRoom, onOpenFile, onJumpToMessage, onClose }: {
  readonly messages: readonly InboxMessageView[];
  readonly recipient: MailRecipient;
  readonly toggleRoom: boolean;
  readonly onOpenFile: (file: MailboxFile) => void;
  readonly onJumpToMessage: (messageId: string) => void;
  readonly onClose: () => void;
}): ReactNode {
  const files = [...new Map(
    messages.flatMap((message) => message.files ?? []).map((file) => [`${file.source}:${file.id}`, file]),
  ).values()];
  const waiting = openQuestionMessage(messages);
  const answered = messages.flatMap((message) => {
    const answers = message.inbox?.answers ?? [];
    const questions = questionLetterFor(messages, message)?.inbox?.questions ?? [];
    return pairAnswersWithQuestions(questions, answers).map((answer) => ({ id: message.id, ...answer }));
  });
  const id = recipient.addressKey;

  return (
    <aside className="mail-details-panel" aria-label="Conversation details" data-testid="mail-details-panel">
      <div className="workspace-header flex shrink-0 items-center gap-2 border-b border-border px-4">
        <h2 className="min-w-0 flex-1 truncate text-sm">Details</h2>
        <TooltipIconButton tooltip="Hide details" onClick={onClose} data-testid="mail-details-close">
          <XIcon className="size-4" />
        </TooltipIconButton>
        {toggleRoom && <PaneToggleSlot />}
      </div>

      <div className="mail-details-body">
        <Section title="Decisions" count={answered.length + (waiting ? 1 : 0)}>
          {waiting && (
            <button type="button" className="mail-details-row text-sm" onClick={() => onJumpToMessage(waiting.id)}
              data-testid="mail-details-open-decision">
              <span className="mail-decision-tag shrink-0 text-xs">
                <CircleHelpIcon aria-hidden className="size-3" />Waiting
              </span>
              <span className="truncate">{waiting.inbox?.questions?.[0]?.prompt}</span>
            </button>
          )}
          {answered.map((answer, index) => (
            <button key={index} type="button" className="mail-details-row text-sm"
              onClick={() => onJumpToMessage(answer.id)} data-testid="mail-details-decision"
              title={`${answer.prompt}: ${[...answer.choices, answer.note].filter(Boolean).join(", ")}`}>
              <span className="mail-tag shrink-0 text-xs">
                <CircleCheckIcon aria-hidden className="size-3" />Answered
              </span>
              <span className="truncate">{answer.prompt}</span>
            </button>
          ))}
          {!waiting && answered.length === 0 && <p className="mail-details-row text-sm text-content-tertiary">None yet</p>}
        </Section>

        <Section title="Files" count={files.length}>
          {files.length ? (
            <AttachmentFooter files={files} onOpenFile={onOpenFile} compact />
          ) : <p className="mail-details-row text-sm text-content-tertiary">None yet</p>}
        </Section>

        <Section title="Session">
          <dl>
            <Property label="Name"><span className="truncate">{recipient.title}</span></Property>
            <Property label="Status">{recipient.live ? "Running" : "Stopped"}</Property>
            {recipient.project && <Property label="Project"><span className="truncate">{recipient.project}</span></Property>}
            {recipient.node && <Property label="Node"><span className="truncate">{recipient.node}</span></Property>}
            <Property label="Grove ID">
              {/* The middle gives way, so both ends stay readable. */}
              <span className="flex min-w-0 font-mono text-xs" title={id}>
                <span className="truncate">{id.slice(0, -6)}</span>{id.slice(-6)}
              </span>
              <TooltipIconButton tooltip="Copy Grove ID" onClick={() => void navigator.clipboard.writeText(id)}>
                <CopyIcon className="size-3.5" />
              </TooltipIconButton>
            </Property>
          </dl>
        </Section>

        <Section title="Agent">
          <dl>
            {recipient.provider && (
              <Property label="Provider">
                <AgentMark agentName={recipient.provider} className="size-3.5 shrink-0" />
                <span className="truncate">{recipient.provider}</span>
              </Property>
            )}
            <Property label="Runtime">{recipient.runtime}</Property>
            {recipient.address.agent && <Property label="Slot">{recipient.address.agent}</Property>}
          </dl>
        </Section>
      </div>
    </aside>
  );
}
