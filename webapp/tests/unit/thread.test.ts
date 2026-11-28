import { describe, expect, it } from "vitest";

import { THREAD_INSET, THREAD_WIDTH } from "@/components/grove/workspace/thread-width";
import {
  USER_MESSAGE_CLAMP_HEIGHT,
  USER_MESSAGE_CLAMP_LINES,
  clampStyle,
  showsToggle,
} from "@/components/grove/workspace/user-message";

describe("THREAD_WIDTH", () => {
  it("gives split and full one measure, so opening the work panel restyles nothing", () => {
    // The value is an inherited custom property on the transcript root. A
    // per-mode value restyled every transcript node on each panel toggle.
    expect(THREAD_WIDTH.split).toBe(THREAD_WIDTH.full);
  });

  it("lets the lone transcript use the monitor, but still bounds it", () => {
    // The complaint was a narrow column stranded in the middle of a wide page;
    // the answer is not an unbounded measure, which is unreadable at 34 inches.
    expect(THREAD_WIDTH.full).toContain("100%");
    expect(THREAD_WIDTH.full).toMatch(/\d+rem/);
  });
});

describe("THREAD_INSET", () => {
  it("is keyed by the same modes as the width — one decision, two halves", () => {
    expect(Object.keys(THREAD_INSET).sort()).toEqual(Object.keys(THREAD_WIDTH).sort());
  });

  it("scales on the THREAD's container, never on the viewport", () => {
    // A viewport breakpoint would hand the widest margin to a split pane, which
    // is the narrowest column on the page. `@` variants resolve against the
    // thread root's own `@container`, so the pane's width is what decides.
    for (const mode of Object.values(THREAD_INSET)) {
      for (const step of mode.split(" ").filter((c) => c.includes(":"))) {
        expect(step).toMatch(/^@/);
      }
    }
  });

  it("gives BOTH modes the same gutter: about 15% of the pane each side", () => {
    // The column is centred (`mx-auto`) and 70% wide, which IS 15% either side,
    // and leaves the `full` cap bounding the text rather than the padding.
    expect(THREAD_INSET.split).toBe(THREAD_INSET.full);
    expect(THREAD_INSET.full).toContain("@2xl:w-[70%]");
    expect(THREAD_INSET.full).not.toMatch(/px-\[\d+%\]/);
  });

  it("keeps a flat 16px margin on a pane too narrow to give 30% away", () => {
    expect(THREAD_INSET.full.split(" ")[0]).toBe("px-4");
    expect(THREAD_INSET.full).toContain("@2xl:px-0");
  });

  it("puts the stream and the composer footer on that one column", async () => {
    const { readFileSync } = await import("node:fs");
    const thread = readFileSync("components/grove/workspace/thread.tsx", "utf8");
    // Both column elements are centred, capped by the same variable and take `inset`.
    expect(thread.match(/"mx-auto flex (?:min-h-0 )?w-full max-w-\(--thread-max-width\)[^"]*",\s*inset,/g)).toHaveLength(2);
  });
});

describe("clampStyle", () => {
  it("caps an overflowing bubble and fades its tail", () => {
    const style = clampStyle(true, true);
    expect(style?.maxHeight).toBe(USER_MESSAGE_CLAMP_HEIGHT);
    expect(style?.overflow).toBe("hidden");
    expect(style?.maskImage).toContain("linear-gradient");
  });

  it("does NOT fade a bubble that fits — a two-line prompt stays crisp", () => {
    const style = clampStyle(true, false);
    expect(style?.maxHeight).toBe(USER_MESSAGE_CLAMP_HEIGHT);
    expect(style?.maskImage).toBeUndefined();
  });

  it("removes the cap entirely once expanded, so the full text lays out", () => {
    expect(clampStyle(false, true)).toBeUndefined();
  });

  it("derives its height from the line count in one place", () => {
    expect(USER_MESSAGE_CLAMP_HEIGHT).toBe(`${USER_MESSAGE_CLAMP_LINES * 1.5}rem`);
  });
});

describe("showsToggle", () => {
  it("stays hidden when nothing is hidden — no affordance on a short prompt", () => {
    expect(showsToggle(false, false)).toBe(false);
  });

  it("appears once the bubble overflows", () => {
    expect(showsToggle(true, false)).toBe(true);
  });

  it("survives expansion, which is what stops overflow being reported", () => {
    // Expanding removes the clamp, so `scrollHeight === clientHeight` and the
    // measurement flips false. Keying only on it would delete the control the
    // user just pressed, stranding them expanded.
    expect(showsToggle(false, true)).toBe(true);
  });
});
