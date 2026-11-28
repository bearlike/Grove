"use client";

import { Fragment } from "react";
import { KeyboardIcon } from "lucide-react";

import { PanelSection } from "@/components/grove/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import type { WorkspaceStatus } from "@/lib/grove/api";
import type { components } from "@/lib/grove/api/types.gen";
import { useSendKey } from "@/lib/grove/hooks";
import { cn } from "@/lib/utils";

type SendKey = components["schemas"]["SendKey"];

const KEY_LABELS = {
  "C-c": "Ctrl+C",
  Up: "Up",
  Down: "Down",
  Left: "Left",
  Right: "Right",
  Enter: "Enter",
  Tab: "Tab",
  Escape: "Escape",
} satisfies Record<SendKey, string>;

/**
 * What each key looks like on its cap — one or more caps, and a chord is the
 * case that makes this a list rather than a string.
 *
 * WORDS FOR EVERYTHING A GLYPH WOULD ONLY HINT AT. `↵`, `⇥` and `⎋` are the
 * conventional marks and they are also the ones that render as tofu on a font
 * that lacks them, at the size where nobody can tell tofu from a box glyph. The
 * four arrows stay symbols because they are in every UI font, they are the
 * shortest unambiguous thing a 24px cap can hold, and the cluster's own SHAPE
 * says which is which before the glyph does. Every button carries the word in
 * its accessible name regardless.
 */
const KEY_CAPS = {
  "C-c": ["Ctrl", "C"],
  Up: ["↑"],
  Down: ["↓"],
  Left: ["←"],
  Right: ["→"],
  Enter: ["Enter ↵"],
  Tab: ["Tab"],
  Escape: ["Esc"],
} satisfies Record<SendKey, string[]>;

/**
 * The four keys drawn as an inverted T, EVERY CELL PLACED EXPLICITLY.
 *
 * Positioning only `Up` and letting the other three auto-flow is the obvious
 * version and it is wrong: the flow resumes in the cell after `Up`, so the
 * cluster renders `↑ ←` over `↓ →` — four arrows in a shape that means nothing.
 * A grid that is a PICTURE has to say where each cell goes.
 */
const ARROWS = [
  { key: "Up", cell: "col-start-2 row-start-1" },
  { key: "Left", cell: "col-start-1 row-start-2" },
  { key: "Down", cell: "col-start-2 row-start-2" },
  { key: "Right", cell: "col-start-3 row-start-2" },
] as const;
const COMMANDS = ["Escape", "Tab", "Enter", "C-c"] as const;

/** A cap holding one arrow rather than a word takes the larger optical size. */
/** Caps wider than one unit, as on a real board. */
const WIDE_CAPS = new Set(["Esc", "Tab", "Enter ↵", "Ctrl"]);

/** Liveness is necessary, not sufficient: the daemon owns terminal capability. */
export function canSendKeys(status: WorkspaceStatus): boolean {
  return status === "active" || status === "idle";
}

/**
 * One named key at a time, delivered to the workspace terminal.
 *
 * A CARD ON CONTROLS, not a popover in the shell header. It used to sit beside
 * the pane switcher — a lone verb in a strip that otherwise only reports and
 * navigates — and a trigger there can carry neither a title nor an
 * explanation, so the popover existed mostly to supply the chrome a card gets
 * for free. `PanelSection`'s heading is that title and that description,
 * which is why nothing below re-states them.
 *
 * Named keys have no provider semantics, so Cancel turn is not here: it is a
 * lifecycle verb on the Session section. Nothing here
 * claims a RESULT: the daemon answers once the key reaches the pane, and what
 * the application does with it is the application's business — the Terminal
 * tab is where that shows up.
 */
export function SendKeysCard({
  workspaceId,
  status,
  native = false,
}: {
  workspaceId: string;
  status: WorkspaceStatus;
  /** A Grove-owned session has no terminal to type into, so nothing mounts. */
  native?: boolean;
}) {
  const sendKey = useSendKey(workspaceId);
  const pending = sendKey.isPending;
  const error = sendKey.error;
  const keyLabel = sendKey.variables ? KEY_LABELS[sendKey.variables] : null;
  const keysAvailable = canSendKeys(status) && !native;

  // A native session has no terminal to type into; its cancel is on Session.
  if (!keysAvailable) return null;

  const key = (send: SendKey, className?: string) => (
    <KeyButton
      key={send}
      send={send}
      className={className}
      disabled={pending}
      onSend={() => sendKey.mutate(send)}
    />
  );

  return (
    <PanelSection
      icon={<KeyboardIcon />}
      title="Send keys"
      defaultOpen={false}
      data-testid="send-keys-card"
    >
      {/* One small keyboard: the named keys in a row at the left, the arrows
          as the inverted T every keyboard has at the right. */}
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3" aria-busy={pending}>
        <div
          role="group"
          aria-label="Editing"
          className="flex flex-wrap items-end gap-1.5"
          data-testid="send-keys-commands"
        >
          {COMMANDS.map((send) => key(send))}
        </div>
        <div
          role="group"
          aria-label="Navigation"
          className="grid w-fit grid-cols-3 gap-1"
          data-testid="send-keys-arrows"
        >
          {ARROWS.map(({ key: send, cell }) => key(send, cell))}
        </div>
      </div>
      <p className="text-xs text-content-tertiary">
        Each key goes to the workspace terminal as typed. Ctrl+C may exit the agent; to stop a
        turn without that risk, use Cancel turn under Session.
      </p>
      {sendKey.isPending || sendKey.isSuccess ? (
        <p role="status" className="text-xs text-content-tertiary">
          {sendKey.isPending ? `Sending ${keyLabel}…` : `Delivered ${keyLabel}.`}
        </p>
      ) : null}
      {error && (
        <Alert variant="destructive">
          <AlertDescription>
            Could not deliver {keyLabel}: {error.message}
          </AlertDescription>
        </Alert>
      )}
    </PanelSection>
  );
}

/**
 * ONE KEY, ONE BUTTON. The button is the hit area and the tab stop; the cap or
 * caps inside it are the picture (`.keyboard-key` in `globals.css`: a lit top,
 * a darker skirt under it, and a press that travels down onto the skirt).
 *
 * A chord is still one button. `Ctrl + C` is one simultaneous key, so its two
 * caps share a single press and a single worded name; the `+` between them is
 * plain text, because a separator drawn as a cap reads as a third key.
 */
function KeyButton({
  send,
  disabled,
  onSend,
  className,
}: {
  send: SendKey;
  disabled: boolean;
  onSend: () => void;
  className?: string;
}) {
  return (
    <button
      type="button"
      className={cn("keyboard-press", className)}
      disabled={disabled}
      onClick={onSend}
      aria-label={`Send ${KEY_LABELS[send]}`}
      data-testid={`send-key-${send}`}
    >
      {KEY_CAPS[send].map((cap, index) => (
        <Fragment key={cap}>
          {index > 0 && <span aria-hidden className="text-xs text-content-tertiary">+</span>}
          <kbd aria-hidden className="keyboard-key" data-wide={WIDE_CAPS.has(cap) || undefined}>
            {cap}
          </kbd>
        </Fragment>
      ))}
    </button>
  );
}
