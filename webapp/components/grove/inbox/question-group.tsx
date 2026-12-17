"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  AlertCircleIcon,
  MessageCircleQuestionIcon,
  PencilIcon,
  ReplyIcon,
} from "lucide-react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  areAllQuestionsAnswered,
  isQuestionAnswered,
  recommendedOptionLabel,
  REMOTE_FILE_HINT,
  type QuestionPick,
  type SendOutcomeMessage,
} from "@/lib/grove/adapters/inbox";
import type { InboxQuestion } from "@/lib/grove/api";
import { FileTray, MailAttachButton } from "./file-tray";
import { handleMailPaste, type MailFilesController } from "./use-mail-files";

/**
 * Interactive or historical question batch inside an agent's letter.
 *
 * When `actionable` is true and the user is not writing a plain reply, renders
 * native radio/checkbox groups with optional notes, one shared file tray,
 * and one Send action enabled only once every question has an answer.
 * Never submits on Cmd/Ctrl+Enter.
 *
 * Args:
 *   senderName: Workspace title for accessible section labelling.
 *   questions: Ordered questions from the letter's `inbox.questions`.
 *   actionable: True only for the newest unanswered question letter.
 *   replying: True when the user opened the plain Reply editor instead.
 *   answeredById: Reply message ID that answered this letter, or null.
 *   picks: Current unsent picks keyed by question ID.
 *   files: Shared file staging controller for answers.
 *   canReceiveFiles: False when the recipient runs on a remote runtime.
 *   sending: True while answer upload or delivery is in flight.
 *   outcome: Inline refusal, unknown-delivery, or stale-conflict message.
 *   onChangePick: Update one question's selection or note.
 *   onSend: Submit the structured answer batch.
 *   onReturnToAnswers: Close plain reply mode to return to this question group.
 *   onRevealAnswer: Expand and scroll to the reply letter that answered this ask.
 * Returns:
 *   Question group markup, or null when `questions` is empty.
 */
export function QuestionGroup({
  senderName,
  questions,
  actionable,
  replying,
  answeredById,
  picks,
  files,
  canReceiveFiles,
  sending,
  outcome,
  onChangePick,
  onSend,
  onReturnToAnswers,
  onRevealAnswer,
}: {
  readonly senderName: string;
  readonly questions: readonly InboxQuestion[];
  readonly actionable: boolean;
  readonly replying: boolean;
  readonly answeredById: string | null;
  readonly picks: Readonly<Record<string, QuestionPick>>;
  readonly files: MailFilesController;
  readonly canReceiveFiles: boolean;
  readonly sending: boolean;
  readonly outcome: SendOutcomeMessage | null;
  readonly onChangePick: (questionId: string, next: QuestionPick) => void;
  readonly onSend: () => void;
  readonly onReturnToAnswers: () => void;
  readonly onRevealAnswer: (replyId: string) => void;
}): ReactNode {
  const [openNotes, setOpenNotes] = useState<ReadonlySet<string>>(() => new Set());
  const [focusNoteId, setFocusNoteId] = useState<string | null>(null);
  const noteRefs = useRef<Record<string, HTMLTextAreaElement | null>>({});
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!focusNoteId) return;
    noteRefs.current[focusNoteId]?.focus();
    setFocusNoteId(null);
  }, [focusNoteId]);

  if (questions.length === 0) return null;

  const numbered = questions.length > 1;

  // Non-actionable or folded while writing a plain reply.
  if (!actionable || replying) {
    return (
      <section
        className="mail-card mail-question-history surface-raised mt-3 flex flex-col gap-2 text-sm"
        aria-label={`Questions from ${senderName}`}
        data-testid="mail-question-history"
      >
        {questions.map((question, index) => (
          <div
            key={question.id}
            className="flex items-baseline gap-2 font-medium text-content-secondary"
          >
            {numbered && <span className="mail-mark shrink-0 text-xs tabular-nums">{index + 1}</span>}
            <span>{question.prompt}</span>
          </div>
        ))}

        {actionable && replying ? (
          <div>
            <button
              type="button"
              onClick={onReturnToAnswers}
              className="mail-link-btn inline-flex items-center gap-1 text-sm hover:underline"
            >
              Return to answers
            </button>
          </div>
        ) : answeredById ? (
          <div>
            <button
              type="button"
              onClick={() => onRevealAnswer(answeredById)}
              className="mail-link-btn inline-flex items-center gap-1 text-sm hover:underline"
              data-testid="mail-view-answer"
            >
              <ReplyIcon aria-hidden className="size-3.5" />
              <span>{questions.length === 1 ? "View my answer" : "View my answers"}</span>
            </button>
          </div>
        ) : (
          <p className="text-sm text-content-tertiary">See the newer question below.</p>
        )}
      </section>
    );
  }

  const ready =
    areAllQuestionsAnswered(questions, picks) &&
    !files.hasMissing &&
    !files.uploading &&
    !sending;

  const toggleOption = (question: InboxQuestion, optionIndex: number): void => {
    const current = picks[question.id] ?? { selectedIndexes: [], text: "" };
    const nextIndexes =
      question.kind === "multi_select"
        ? current.selectedIndexes.includes(optionIndex)
          ? current.selectedIndexes.filter((idx) => idx !== optionIndex)
          : [...current.selectedIndexes, optionIndex].sort((a, b) => a - b)
        : [optionIndex];
    onChangePick(question.id, { ...current, selectedIndexes: nextIndexes });
  };

  const updateNote = (questionId: string, text: string): void => {
    const current = picks[questionId] ?? { selectedIndexes: [], text: "" };
    onChangePick(questionId, { ...current, text });
  };

  const revealNote = (questionId: string): void => {
    setOpenNotes((prev) => {
      const next = new Set(prev);
      next.add(questionId);
      return next;
    });
    setFocusNoteId(questionId);
  };

  const waitingFor = files.hasMissing
    ? "Reattach or remove the missing files first"
    : numbered ? "Answer every question first" : "Choose an option or write an answer first";
  const answeredCount = questions.filter((q) => isQuestionAnswered(q, picks[q.id])).length;

  return (
    <section
      className="mail-card mail-question-group surface-raised"
      aria-label={`Questions from ${senderName}`}
      data-testid="mail-question-group"
    >
      <div className="mail-card-head justify-between text-sm">
        <h3 className="mail-question-title font-medium text-content-primary">
          <MessageCircleQuestionIcon
            aria-hidden
            className="size-4 text-content-secondary"
          />
          <span className="truncate">
            {numbered ? "Decisions requested" : "Decision requested"}
          </span>
        </h3>
        <span className="shrink-0 text-xs text-content-tertiary tabular-nums">
          {numbered
            ? `${answeredCount} of ${questions.length} answered`
            : answeredCount === 1
              ? "Ready to send"
              : "Waiting for your reply"}
        </span>
      </div>

      {questions.map((question, qIndex) => {
        const pick = picks[question.id] ?? { selectedIndexes: [], text: "" };
        const options = question.options ?? [];
        const hasOptions = question.kind !== "free_text" && options.length > 0;
        const showNote = !hasOptions || pick.text.length > 0 || openNotes.has(question.id);
        const hint = hasOptions
          ? question.kind === "multi_select"
            ? "Select all that apply"
            : "Choose one"
          : null;

        return (
          // A group, not a fieldset: a legend sits on its fieldset's edge and ignores the padding.
          <div
            key={question.id}
            role="group"
            aria-labelledby={`mail-q-${question.id}`}
            className="mail-question-fieldset"
          >
            <div id={`mail-q-${question.id}`} className="mail-question-prompt text-sm font-semibold text-content-primary">
              {/* Always present: the number and the radios below share this column. */}
              <span className="mail-mark text-xs tabular-nums">{numbered ? qIndex + 1 : null}</span>
              <span className="min-w-0">{question.prompt}</span>
              {hint ? (
                <span className="shrink-0 text-xs font-normal text-content-tertiary">{hint}</span>
              ) : null}
            </div>

            {hasOptions ? (
              <div className="flex flex-col">
                {options.map((option, optIndex) => {
                  const checked = pick.selectedIndexes.includes(optIndex);
                  const { text, recommended } = recommendedOptionLabel(option.label);
                  const inputId = `mail-q-${question.id}-${optIndex}`;
                  return (
                    <label
                      key={inputId}
                      htmlFor={inputId}
                      data-selected={checked ? "true" : undefined}
                      data-recommended={recommended ? "true" : undefined}
                      data-disabled={sending ? "true" : undefined}
                      className="mail-option text-sm select-none"
                      data-testid="mail-question-option"
                    >
                      <input
                        id={inputId}
                        type={question.kind === "multi_select" ? "checkbox" : "radio"}
                        name={`mail-q-${question.id}`}
                        checked={checked}
                        disabled={sending}
                        onChange={() => toggleOption(question, optIndex)}
                      />
                      <span className="flex min-w-0 flex-col">
                        <span className="flex flex-wrap items-center gap-2 font-medium text-content-primary">
                          <span>{text}</span>
                          {recommended ? (
                            <span className="mail-tag text-xs">Recommended</span>
                          ) : null}
                        </span>
                        {option.description ? (
                          <span className="text-content-secondary">
                            {option.description}
                          </span>
                        ) : null}
                      </span>
                    </label>
                  );
                })}
              </div>
            ) : null}

            <div className="mail-question-note-wrap">
              {showNote ? (
                <Textarea
                  ref={(node) => {
                    noteRefs.current[question.id] = node;
                  }}
                  value={pick.text}
                  disabled={sending}
                  rows={2}
                  aria-label={hasOptions ? `Note for ${question.prompt}` : question.prompt}
                  placeholder={
                    hasOptions ? "Add a note or write your own answer" : "Your answer"
                  }
                  onChange={(event) => updateNote(question.id, event.target.value)}
                  onPaste={(event) =>
                    handleMailPaste(event, {
                      files,
                      canAttach: canReceiveFiles,
                      disabled: sending,
                      blockedMessage: REMOTE_FILE_HINT,
                    })
                  }
                  className="min-h-16 text-sm"
                  data-testid={`mail-question-note-${question.id}`}
                />
              ) : (
                <button
                  type="button"
                  disabled={sending}
                  onClick={() => revealNote(question.id)}
                  className="mail-link-btn inline-flex items-center gap-1 text-sm hover:underline"
                >
                  <PencilIcon aria-hidden className="size-3.5" />
                  <span>Add a note</span>
                </button>
              )}
            </div>
          </div>
        );
      })}

      {outcome ? (
        <div className="mail-question-fieldset">
          <Alert variant={outcome.tone === "error" ? "destructive" : "default"} role="alert">
            <AlertCircleIcon aria-hidden className="size-4" />
            <AlertDescription>{outcome.text}</AlertDescription>
          </Alert>
        </div>
      ) : null}

      <FileTray
        files={files}
        disabled={sending}
        onPickReattach={canReceiveFiles ? () => fileInputRef.current?.click() : undefined}
        className="mail-question-fieldset"
      />

      <div className="mail-card-foot mail-question-actions justify-between">
        <MailAttachButton
          inputRef={fileInputRef}
          onSelect={files.addFiles}
          disabled={sending || !canReceiveFiles}
          tooltip={canReceiveFiles ? "Attach files" : REMOTE_FILE_HINT}
        />

        {/* A disabled button cannot show a tooltip, so its wrapper says why. */}
        <span title={ready || sending ? undefined : waitingFor}>
          <Button
            type="button"
            size="lg"
            disabled={!ready}
            onClick={onSend}
            className="mail-primary-btn"
            data-testid="mail-send-answer"
          >
            {sending
              ? "Sending..."
              : questions.length > 1
                ? "Send answers"
                : "Send answer"}
          </Button>
        </span>
      </div>
    </section>
  );
}
