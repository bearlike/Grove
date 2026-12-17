"use client";

import { useEffect, useRef } from "react";

/** Handlers invoked by Grove Inbox keyboard shortcuts. */
export interface MailShortcutHandlers {
  readonly enabled: boolean;
  readonly hasOpenThread: boolean;
  readonly hasSelection: boolean;
  readonly isComposeOpen: boolean;
  readonly isReplying: boolean;
  readonly onCompose: () => void;
  readonly onFocusSearch: () => void;
  readonly onMoveFocus: (delta: 1 | -1) => void;
  readonly onOpenFocused: () => void;
  readonly onBack: () => void;
  readonly onReply: () => void;
  readonly onArchive: () => void;
  readonly onPin: () => void;
  readonly onToggleSelect: () => void;
  readonly onOpenLabels: () => void;
  readonly onMarkUnread: () => void;
  readonly onMarkRead: () => void;
  readonly onEscape: () => void;
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return target.closest("[role='menuitem'], [role='menuitemcheckbox'], [role='combobox']") !== null;
}

/**
 * Bind Gmail-style single-key shortcuts for Inbox navigation and triage.
 *
 * Suppresses single-letter shortcuts while focus is in any text field, select,
 * or open menu. `Cmd/Ctrl+Enter` is handled inside the plain-text Compose and
 * Reply editors only and never triggers structured answer submission.
 *
 * Args:
 *   handlers: Action callbacks and current page flags.
 */
export function useMailShortcuts(handlers: MailShortcutHandlers): void {
  const ref = useRef(handlers);
  ref.current = handlers;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      const h = ref.current;
      if (!h.enabled) return;

      if (event.key === "Escape") {
        // Let Radix popovers, dialogs, and dropdowns handle their own Escape first.
        const target = event.target instanceof Element ? event.target : null;
        if (target?.closest("[data-radix-popper-content-wrapper], [role='dialog']:not(.mail-compose)")) {
          return;
        }
        if (h.isComposeOpen || h.isReplying) {
          event.preventDefault();
          h.onEscape();
        }
        return;
      }

      if (h.isComposeOpen || event.metaKey || event.ctrlKey || event.altKey) return;
      if (isEditableTarget(event.target)) return;

      const key = event.key;
      if (key === "c") {
        event.preventDefault();
        h.onCompose();
        return;
      }
      if (key === "/") {
        event.preventDefault();
        h.onFocusSearch();
        return;
      }
      if (key === "j") {
        event.preventDefault();
        h.onMoveFocus(1);
        return;
      }
      if (key === "k") {
        event.preventDefault();
        h.onMoveFocus(-1);
        return;
      }
      if (key === "o") {
        event.preventDefault();
        h.onOpenFocused();
        return;
      }
      if (key === "u") {
        if (h.hasOpenThread) {
          event.preventDefault();
          h.onBack();
        }
        return;
      }
      if (key === "r") {
        if (h.hasOpenThread) {
          event.preventDefault();
          h.onReply();
        }
        return;
      }
      if (key === "e") {
        event.preventDefault();
        h.onArchive();
        return;
      }
      if (key === "s") {
        event.preventDefault();
        h.onPin();
        return;
      }
      if (key === "x") {
        event.preventDefault();
        h.onToggleSelect();
        return;
      }
      if (key === "l") {
        if (h.hasSelection || h.hasOpenThread) {
          event.preventDefault();
          h.onOpenLabels();
        }
        return;
      }
      if (key === "U") {
        event.preventDefault();
        h.onMarkUnread();
        return;
      }
      if (key === "I") {
        event.preventDefault();
        h.onMarkRead();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
