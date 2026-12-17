"use client";

import { useState, type ReactNode } from "react";
import {
  ChevronDownIcon,
  CopyIcon,
  EllipsisVerticalIcon,
  Minimize2Icon,
  PaperclipIcon,
  QuoteIcon,
  ReplyIcon,
  StarIcon,
} from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { AgentMark } from "@/components/grove/agent-mark";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type {
  MailRecipient,
  QuestionPick,
  SendOutcomeMessage,
} from "@/lib/grove/adapters/inbox";
import type { InboxMessageView, InboxQuestion, MailboxFile } from "@/lib/grove/api";
import { AnswerList } from "./answer-list";
import { AttachmentFooter } from "./attachment-footer";
import { LetterBody } from "./letter-body";
import { MailAvatar } from "./mail-avatar";
import { MailDate } from "./mail-date";
import { QuestionGroup } from "./question-group";
import type { MailFilesController } from "./use-mail-files";

export interface MailLetterProps {
  readonly message: InboxMessageView;
  readonly recipient: MailRecipient;
  readonly userLabel?: string;
  readonly subject?: string;
  readonly expanded: boolean;
  readonly starred?: boolean;
  readonly actionableQuestion: boolean;
  readonly replying: boolean;
  readonly answeredQuestions: readonly InboxQuestion[];
  readonly picks: Readonly<Record<string, QuestionPick>>;
  readonly answerFiles: MailFilesController;
  readonly answerSending: boolean;
  readonly answerOutcome: SendOutcomeMessage | null;
  readonly onToggleExpand: () => void;
  readonly onToggleStar?: () => void;
  readonly onStartReply: () => void;
  readonly onQuote?: (body: string) => void;
  readonly onChangePick: (questionId: string, next: QuestionPick) => void;
  readonly onSendAnswers: () => void;
  readonly onReturnToAnswers: () => void;
  readonly onRevealAnswer: (replyId: string) => void;
  readonly onOpenFile: (file: MailboxFile) => void;
}

/**
 * One letter inside a conversation thread.
 *
 * Folded and open letters share one head: the avatar in its column, the name
 * on the text edge and the date and star on the right. A folded letter shows a
 * plain text preview where an open one shows its to line. The to line opens the
 * letter's details in a popover. An open letter adds the Markdown body, an optional QuestionGroup or AnswerList,
 * and AttachmentFooter as the final child of the article.
 *
 * Args:
 *   props: Letter data, state flags, and callbacks.
 * Returns:
 *   Rendered `<article>` for this letter.
 */
export function MailLetter({
  message,
  recipient,
  userLabel = "Me",
  subject,
  expanded,
  starred = false,
  actionableQuestion,
  replying,
  answeredQuestions,
  picks,
  answerFiles,
  answerSending,
  answerOutcome,
  onToggleExpand,
  onToggleStar,
  onStartReply,
  onQuote,
  onChangePick,
  onSendAnswers,
  onReturnToAnswers,
  onRevealAnswer,
  onOpenFile,
}: MailLetterProps): ReactNode {
  const [detailsOpen, setDetailsOpen] = useState(false);

  const isOutgoing = message.direction === "out";
  const senderName = isOutgoing ? userLabel : recipient.title;
  const recipientSummary = isOutgoing
    ? `to ${recipient.title}${recipient.location ? ` · ${recipient.location}` : ""}`
    : `to me${recipient.location ? ` · ${recipient.location}` : ""}`;
  const files = message.files ?? [];
  const questions = message.inbox?.questions ?? [];
  const answers = message.inbox?.answers ?? [];
  const hasAnswers = answers.length > 0;
  // Folded preview stays plain text and collapses line breaks into one scannable line.
  const foldedPreview = message.body.replace(/\s+/g, " ").trim();

  const copyMessageText = (): void => {
    if (typeof navigator === "undefined" || !navigator.clipboard) return;
    void navigator.clipboard.writeText(message.body).catch(() => {});
  };

  if (!expanded) {
    return (
      <article
        className="mail-letter"
        data-closed="true"
        data-starred={starred ? "true" : undefined}
        data-message-id={message.id}
        data-testid="mail-letter"
      >
        {/* The open letter's head: same avatar, same name, the preview where the to line goes. */}
        <button
          type="button"
          aria-expanded="false"
          onClick={onToggleExpand}
          className="mail-letter-closed-btn focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-ring"
        >
          <MailAvatar name={senderName} toneKey={recipient.addressKey} self={isOutgoing} size="lg" />
          <span className="flex min-w-0 flex-col gap-1">
            <span className="truncate text-sm font-semibold text-content-primary" title={senderName}>
              {senderName}
            </span>
            <span className="truncate text-sm text-content-tertiary">
              {foldedPreview || (hasAnswers ? "Answered questions" : "")}
            </span>
          </span>
        </button>

        <div className="mail-letter-head-actions">
          {actionableQuestion ? (
            <span className="mail-decision-tag shrink-0 text-xs">Decision waiting</span>
          ) : null}
          {files.length > 0 ? (
            <PaperclipIcon
              aria-label={`${files.length} attached`}
              className="size-3.5 shrink-0 text-content-tertiary"
            />
          ) : null}
          <MailDate
            iso={message.created_at}
            className="px-1 text-xs text-content-tertiary tabular-nums"
          />
          {onToggleStar ? (
            <TooltipIconButton
              type="button"
              variant="ghost"
              size="icon-xs"
              tooltip={starred ? "Unstar message" : "Star message"}
              aria-pressed={starred}
              data-starred={starred ? "true" : undefined}
              className="mail-star-btn"
              onClick={onToggleStar}
              data-testid="mail-letter-star"
            >
              <StarIcon className="size-4" />
            </TooltipIconButton>
          ) : null}
        </div>
      </article>
    );
  }

  return (
    <article
      className="mail-letter"
      data-expanded="true"
      data-starred={starred ? "true" : undefined}
      data-message-id={message.id}
      data-testid="mail-letter"
    >
      <div className="mail-letter-avatar">
        <MailAvatar
          name={senderName}
          toneKey={recipient.addressKey}
          self={isOutgoing}
          size="lg"
        />
      </div>

      <header className="mail-letter-head">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <button
            type="button"
            aria-expanded="true"
            onClick={onToggleExpand}
            className="w-fit max-w-full truncate text-left text-sm font-semibold text-content-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            data-testid="mail-letter-sender"
          >
            {senderName}
          </button>

          {/* Gmail's details: a popover under the to line, so opening it never moves the letter. */}
          <Popover open={detailsOpen} onOpenChange={setDetailsOpen}>
            <PopoverTrigger asChild>
              <button
                type="button"
                title="Show details"
                className="inline-flex w-fit max-w-full items-center gap-1 text-left text-xs text-content-tertiary hover:text-content-secondary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                data-testid="mail-letter-details-toggle"
              >
                <span className="truncate">{recipientSummary}</span>
                <ChevronDownIcon aria-hidden className="size-3.5 shrink-0" />
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              aria-label="Message details"
              className="w-[min(26rem,calc(100vw-2rem))] text-sm"
              data-testid="mail-letter-details"
            >
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
                <dt className="text-content-tertiary">From</dt>
                <dd className="min-w-0 break-words text-content-primary">
                  {isOutgoing ? userLabel : recipient.title}
                </dd>

                <dt className="text-content-tertiary">To</dt>
                <dd className="min-w-0 break-words text-content-primary">
                  {isOutgoing ? recipient.title : userLabel}
                </dd>

                <dt className="text-content-tertiary">Date</dt>
                <dd className="min-w-0 text-content-primary">
                  <time dateTime={message.created_at} suppressHydrationWarning>
                    {new Date(message.created_at).toLocaleString()}
                  </time>
                </dd>

                {recipient.project ? (
                  <>
                    <dt className="text-content-tertiary">Project</dt>
                    <dd className="min-w-0 break-words text-content-primary">{recipient.project}</dd>
                  </>
                ) : null}

                {recipient.node ? (
                  <>
                    <dt className="text-content-tertiary">Node</dt>
                    <dd className="min-w-0 break-words text-content-primary">{recipient.node}</dd>
                  </>
                ) : null}

                {recipient.provider ? (
                  <>
                    <dt className="text-content-tertiary">Provider</dt>
                    <dd className="flex min-w-0 items-center gap-1.5 text-content-primary">
                      <AgentMark agentName={recipient.provider} className="size-3.5 shrink-0" />
                      <span className="truncate">{recipient.provider}</span>
                    </dd>
                  </>
                ) : null}

                <dt className="text-content-tertiary">Grove ID</dt>
                <dd className="min-w-0 break-all font-mono text-xs text-content-primary">
                  {recipient.addressKey}
                </dd>
              </dl>
            </PopoverContent>
          </Popover>
        </div>

        <div className="mail-letter-head-actions">
          <MailDate
            iso={message.created_at}
            className="px-1 text-xs text-content-tertiary tabular-nums"
          />

          {onToggleStar ? (
            <TooltipIconButton
              type="button"
              variant="ghost"
              size="icon-xs"
              tooltip={starred ? "Unstar message" : "Star message"}
              aria-pressed={starred}
              data-starred={starred ? "true" : undefined}
              className="mail-star-btn"
              onClick={onToggleStar}
              data-testid="mail-letter-star"
            >
              <StarIcon className="size-4" />
            </TooltipIconButton>
          ) : null}

          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon-xs"
            tooltip={`Reply to ${recipient.title}`}
            className="mail-letter-head-reply"
            onClick={onStartReply}
          >
            <ReplyIcon className="size-4" />
          </TooltipIconButton>

          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <TooltipIconButton
                type="button"
                variant="ghost"
                size="icon-xs"
                tooltip="More message actions"
                data-testid="mail-letter-more"
              >
                <EllipsisVerticalIcon className="size-4" />
              </TooltipIconButton>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={onStartReply}>
                <ReplyIcon aria-hidden className="size-4" />
                <span>Reply</span>
              </DropdownMenuItem>
              {onQuote ? (
                <DropdownMenuItem onSelect={() => onQuote(message.body)}>
                  <QuoteIcon aria-hidden className="size-4" />
                  <span>Quote message</span>
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuItem onSelect={copyMessageText}>
                <CopyIcon aria-hidden className="size-4" />
                <span>Copy text</span>
              </DropdownMenuItem>
              {onToggleStar ? (
                <DropdownMenuItem onSelect={onToggleStar}>
                  <StarIcon aria-hidden className="size-4" />
                  <span>{starred ? "Unstar message" : "Star message"}</span>
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={onToggleExpand}>
                <Minimize2Icon aria-hidden className="size-4" />
                <span>Collapse message</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </header>

      <div className="mail-letter-body min-w-0">
        {/* Do not repeat machine-formatted answer prose when AnswerList renders the structured answers. */}
        {!hasAnswers ? <LetterBody body={message.body} subject={subject} /> : null}

        {hasAnswers ? (
          <AnswerList questions={answeredQuestions} answers={answers} />
        ) : null}

        {questions.length > 0 ? (
          <QuestionGroup
            senderName={recipient.title}
            questions={questions}
            actionable={actionableQuestion}
            replying={replying}
            answeredById={message.answered_by ?? null}
            picks={picks}
            files={answerFiles}
            canReceiveFiles={recipient.canReceiveFiles}
            sending={answerSending}
            outcome={answerOutcome}
            onChangePick={onChangePick}
            onSend={onSendAnswers}
            onReturnToAnswers={onReturnToAnswers}
            onRevealAnswer={onRevealAnswer}
          />
        ) : null}
      </div>

      {/* Attachments always finish the individual letter as the last child of the article. */}
      <AttachmentFooter
        files={files}
        onOpenFile={onOpenFile}
        workspaceId={recipient.address.workspace_id}
      />
    </article>
  );
}
