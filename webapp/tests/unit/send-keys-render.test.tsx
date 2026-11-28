import { readFileSync } from "node:fs";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { SendKeysCard } from "@/components/grove/workspace/send-keys";

/**
 * The Send keys card is a row of BUTTONS that happen to contain keycaps, and
 * every assertion here defends that sentence against the shape it used to have.
 *
 * It shipped as `xs` `ghost` buttons: a 24px transparent hit area with a muted
 * keycap floating on it, so the only visible edge on the control belonged to a
 * label. Nothing was wrong with it functionally, which is exactly why it
 * survived review — the failure is that a reader cannot see where the target is.
 *
 * The other half is the chord. `Ctrl + C` is ONE simultaneous key and therefore
 * ONE button and ONE tab stop; two caps inside it are decoration, announced
 * once through the button's own worded name. A chord rendered as two controls
 * would be two sequential sends, which is a different key.
 */
function render(props?: { status?: "active" | "paused" }): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <SendKeysCard
        workspaceId="w1"
        status={props?.status ?? "active"}
      />
    </QueryClientProvider>,
  );
}

/** Every `<button>` open tag, so a count is a count of CONTROLS. */
function buttons(html: string): string[] {
  return html.match(/<button[^>]*>/g) ?? [];
}

describe("Send keys buttons", () => {
  it("draws each key as one pressable button holding a keyboard cap", () => {
    const html = render();
    const keys = buttons(html).filter((tag) => tag.includes("send-key-"));

    // Eight keys, no interrupt. Information affordances name their regions but
    // are not keys, so this census deliberately identifies controls by their
    // stable delivery test id.
    expect(keys).toHaveLength(8);
    // The button owns the press, the focus ring and the 24px floor
    // (`.keyboard-press`); the cap inside is the picture (`.keyboard-key`).
    expect(keys.every((tag) => tag.includes("keyboard-press"))).toBe(true);
    const css = readFileSync("app/globals.css", "utf8");
    expect(css).toMatch(/\.keyboard-press \{[^}]*min-height: 24px;/);
    // A real key travels: the face moves down onto its skirt when pressed.
    expect(css).toMatch(/\.keyboard-press:active \.keyboard-key \{\s*transform: translateY\(3px\);/);
  });

  it("puts a chord in ONE button with a separator that is not a third key", () => {
    const html = render();
    const chord = html.match(/<button[^>]*data-testid="send-key-C-c"[\s\S]*?<\/button>/)?.[0];

    expect(chord).toBeDefined();
    expect(chord).toContain("Ctrl");
    expect(chord).toContain(">C<");
    expect(chord).toContain(">+<");
    // Two caps and one separator — the `+` is a plain span, so a screen reader
    // and a hit test both see one control.
    expect(chord?.match(/class="keyboard-key"/g)).toHaveLength(2);
    expect(buttons(chord ?? "")).toHaveLength(1);
    expect(chord).toContain('aria-label="Send Ctrl+C"');
  });

  it("hides the caps behind one worded accessible name per button", () => {
    const html = render();

    for (const [key, name] of [
      ["Up", "Send Up"],
      ["Enter", "Send Enter"],
      ["Escape", "Send Escape"],
      ["C-c", "Send Ctrl+C"],
    ] as const) {
      const tag = buttons(html).find((b) => b.includes(`data-testid="send-key-${key}"`));
      expect(tag, key).toContain(`aria-label="${name}"`);
    }
    // The decorative caps are announced by nothing; the name above is the whole
    // announcement, so `Ctrl C` never reads as a second label after it.
    // Nine caps for eight keys: the chord has two.
    expect(html.match(/<kbd aria-hidden="true" class="keyboard-key"/g)).toHaveLength(9);
  });

  it("colours the cap from its own per-theme tokens, never a call-site class", () => {
    const html = render();
    const css = readFileSync("app/globals.css", "utf8");

    expect(html).not.toContain("bg-foreground");
    expect(css).toMatch(/:root \{\s*--key-top:/);
    expect(css).toMatch(/\.dark \{\s*--key-top:/);
  });

  it("keeps the arrows as a directional cluster and the commands as a list", () => {
    const html = render();

    expect(html).toContain('data-testid="send-keys-arrows"');
    expect(html).toContain('data-testid="send-keys-commands"');
    expect(html).toContain('aria-label="Navigation"');
    // EVERY cell is placed, not just Up. Positioning one and letting the rest
    // auto-flow renders `↑ ←` over `↓ →` — four arrows in a shape that means
    // nothing — and it looks correct in the source, which is why it shipped
    // once and why the census below is per-key rather than per-cluster.
    for (const [key, cell] of [
      ["Up", "col-start-2 row-start-1"],
      ["Left", "col-start-1 row-start-2"],
      ["Down", "col-start-2 row-start-2"],
      ["Right", "col-start-3 row-start-2"],
    ] as const) {
      const tag = buttons(html).find((b) => b.includes(`data-testid="send-key-${key}"`));
      expect(tag, key).toContain(cell);
    }
  });

  it("leaves Cancel turn to the Session section's lifecycle, never a ninth keycap", () => {
    const html = render();

    expect(html).not.toContain('data-testid="chat-interrupt"');
    expect(buttons(html).filter((tag) => tag.includes("send-key-"))).toHaveLength(8);
  });

  it("is not mounted when the workspace cannot take terminal input", () => {
    expect(render({ status: "paused" })).toBe("");
  });
});
