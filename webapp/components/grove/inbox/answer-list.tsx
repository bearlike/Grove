"use client";

import type { ReactNode } from "react";

import { pairAnswersWithQuestions } from "@/lib/grove/adapters/inbox";
import type { InboxQuestion, QuestionAnswerItem } from "@/lib/grove/api";

/**
 * Displays a sent reply's structured answers paired with their original prompts.
 *
 * Prompts and answers stay plain text so machine-formatted reply prose is never
 * duplicated as a second paragraph.
 *
 * Args:
 *   questions: Original questions from the asking letter (may be empty if unavailable).
 *   answers: Ordered answers recorded on the reply letter.
 * Returns:
 *   Definition list of prompts and decisions, or null when `answers` is empty.
 */
export function AnswerList({
  questions,
  answers,
}: {
  readonly questions: readonly InboxQuestion[];
  readonly answers: readonly QuestionAnswerItem[];
}): ReactNode {
  if (answers.length === 0) return null;
  const paired = pairAnswersWithQuestions(questions, answers);
  const numbered = paired.length > 1;

  return (
    <dl
      className="mail-card mail-answer-list surface-raised flex flex-col gap-3 text-sm"
      data-testid="mail-answer-list"
    >
      {paired.map((item, index) => {
        const decision = item.choices.length > 0 ? item.choices.join(", ") : item.note ?? "";
        const qualifyingNote = item.choices.length > 0 ? item.note : null;

        return (
          <div
            key={`${index}-${item.prompt}`}
            className="mail-answer-item flex flex-col gap-1 pt-3 first:pt-0"
          >
            <dt className="flex items-baseline gap-2 text-xs font-medium text-content-secondary">
              {numbered ? (
                <span className="mail-mark shrink-0 text-xs tabular-nums">{index + 1}</span>
              ) : null}
              <span>{item.prompt}</span>
            </dt>
            <dd className={numbered ? "pl-7" : undefined}>
              <span className="block font-semibold text-content-primary whitespace-pre-wrap">
                {decision}
              </span>
              {qualifyingNote ? (
                <p className="mt-1 text-content-secondary whitespace-pre-wrap">
                  {qualifyingNote}
                </p>
              ) : null}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}
