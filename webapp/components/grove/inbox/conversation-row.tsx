"use client";

import type { MouseEvent, ReactNode } from "react";
import Link from "next/link";
import { ArchiveIcon, FlagIcon, PaperclipIcon, PinIcon, ReplyIcon } from "lucide-react";

import { MailDate } from "./mail-date";
import { FileLabel } from "./attachment-footer";
import {
  conversationHasParticipation,
  conversationShowsReplyArrow,
  conversationShowsSentPrefix,
  isConversationUnread,
  displayLabels,
  isHighPriority,
  mailboxAddressKey,
  type MailRecipient,
  type MailView,
} from "@/lib/grove/adapters/inbox";
import type { InboxConversationView } from "@/lib/grove/api";
import { MailLabel } from "./label-menu";
import { MailAvatar } from "./mail-avatar";

/**
 * One conversation row in the Inbox index.
 *
 * Renders a real navigation link alongside an independent checkbox so keyboard
 * users and screen readers can open or select a row without overlapping controls.
 *
 * Args:
 *   conversation: Conversation summary from the daemon.
 *   recipient: Resolved workspace identity for location and address lines.
 *   view: Active mail view tab.
 *   href: Deep link URL (`/inbox?view=...&c=...`) for this conversation.
 *   selected: True when this conversation is currently open in the reader.
 *   checked: True when this conversation is checked for bulk actions.
 *   showLocation: True when another workspace shares the title or Sent view is active.
 *   draftPreview: Local unsent reply or answer text, or null when no draft exists.
 *   onOpen: Handler called when the row link is activated.
 *   onToggleCheck: Handler called when the row checkbox changes.
 * Returns:
 *   Rendered conversation row element.
 */
export function ConversationRow({
  conversation,
  recipient,
  view,
  href,
  selected = false,
  checked = false,
  showLocation = false,
  draftPreview = null,
  onOpen,
  onToggleCheck,
}: {
  readonly conversation: InboxConversationView;
  readonly recipient: MailRecipient;
  readonly view: MailView;
  readonly href: string;
  readonly selected?: boolean;
  readonly checked?: boolean;
  readonly showLocation?: boolean;
  readonly draftPreview?: string | null;
  readonly onOpen: (threadId: string) => void;
  readonly onToggleCheck: (threadId: string) => void;
}): ReactNode {
  const unread = isConversationUnread(conversation);
  const sentPrefix = conversationShowsSentPrefix(conversation, view);
  const participated = conversationHasParticipation(conversation);
  const showReply = conversationShowsReplyArrow(conversation);
  const highPriority = isHighPriority(conversation.labels);
  const labels = displayLabels(conversation.labels);
  const addressKey = mailboxAddressKey(conversation.workspace);
  const displayName = recipient.title || conversation.workspace_title || addressKey;
  const hasDraft = draftPreview !== null;
  const previews = conversation.file_previews?.slice(0, 2) ?? [];
  const snippet = draftPreview && draftPreview.trim() ? draftPreview.trim() : conversation.preview;

  const handleLinkClick = (event: MouseEvent<HTMLAnchorElement>): void => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }
    event.preventDefault();
    onOpen(conversation.thread_id);
  };

  return (
    <div
      data-row={conversation.thread_id}
      data-testid="mail-row"
      data-unread={unread ? "true" : undefined}
      data-current={selected ? "true" : undefined}
      data-checked={checked ? "true" : undefined}
      className="mail-row flex items-start"
    >
      <label
        className="mail-check-holder"
        title={`Select ${displayName}`}
      >
        <MailAvatar name={displayName} toneKey={addressKey} />
        <input
          type="checkbox"
          aria-label={`Select ${displayName}: ${conversation.subject}`}
          checked={checked}
          onChange={() => onToggleCheck(conversation.thread_id)}
        />
      </label>

      <Link
        href={href}
        aria-current={selected ? "true" : undefined}
        onClick={handleLinkClick}
        className="mail-row-link flex min-w-0 flex-1 flex-col focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        data-testid="mail-row-link"
      >
        <div className="mail-row-names flex min-w-0 items-center justify-between gap-2">
          <div className="mail-row-who flex min-w-0 items-center gap-2">
            {unread && <span className="sr-only">Unread</span>}
            <span className="mail-row-sender truncate text-sm" title={displayName}>
              {sentPrefix ? `To: ${displayName}` : displayName}
              {!sentPrefix && participated ? ", me" : ""}
            </span>
            {conversation.messages > 1 ? (
              <span className="shrink-0 text-sm text-content-tertiary tabular-nums">
                {conversation.messages}
              </span>
            ) : null}
            {hasDraft ? (
              <span className="mail-draft-label shrink-0 text-sm">Draft</span>
            ) : null}
            {showLocation && recipient.location ? (
              <span className="mail-row-location min-w-0 truncate text-xs text-content-tertiary">
                {recipient.location}
              </span>
            ) : null}
          </div>

          <div className="mail-row-indicators flex shrink-0 items-center gap-2 text-content-tertiary">
            {showReply ? (
              <ReplyIcon aria-label="Replied" className="size-3.5 shrink-0" />
            ) : null}
            {conversation.pinned ? (
              <PinIcon aria-label="Pinned" className="size-3.5 shrink-0" />
            ) : null}
            {highPriority ? (
              <FlagIcon aria-label="High priority" className="size-3.5 shrink-0 text-content-primary" />
            ) : null}
            <MailDate
              iso={conversation.last_at}
              className="mail-row-time shrink-0 text-xs text-content-tertiary tabular-nums"
            />
          </div>
        </div>

        {/* What it is about. The preview sits beside the subject when there is room and under it when there is not. */}
        <div className="mail-row-what">
        <div className="mail-row-subject-line flex min-w-0 items-center gap-2">
          {conversation.archived ? (
            <span className="mail-tag shrink-0 text-xs">
              <ArchiveIcon aria-hidden className="size-3" />
              Archived
            </span>
          ) : null}
          {conversation.needs_answer && (
            <span className="mail-decision-tag shrink-0 text-xs">Needs answer</span>
          )}
          {/* Gmail's labels before the subject. Two, so a row never spends more than three tones. */}
          {labels.slice(0, 2).map((label) => <MailLabel key={label} label={label} />)}
          {labels.length > 2 && (
            <span className="mail-tag shrink-0 text-xs" title={labels.slice(2).join(", ")}>+{labels.length - 2}</span>
          )}
          <span className="mail-row-subject truncate text-sm" title={conversation.subject}>
            {conversation.subject}
          </span>
        </div>

        {snippet ? (
          <div className="mail-row-snippet truncate text-sm">
            {snippet}
          </div>
        ) : null}
        </div>

        {conversation.files > 0 ? (
          <div className="mail-row-files flex items-center text-sm text-content-tertiary tabular-nums">
            {previews.length ? (
              <>
                {previews.map((file, i) => <FileLabel file={file} key={`${file.id}:${i}`} />)}
                {conversation.files > previews.length && (
                  <span className="shrink-0 text-xs">+{conversation.files - previews.length}</span>
                )}
              </>
            ) : (
              <>
                <PaperclipIcon aria-hidden className="size-3 shrink-0" />
                <span>{conversation.files === 1 ? "1 file" : `${conversation.files} files`}</span>
              </>
            )}
          </div>
        ) : null}
      </Link>
    </div>
  );
}
