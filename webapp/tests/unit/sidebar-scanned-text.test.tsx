import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  LoopingText,
  ScannedTextScope,
} from "@/components/grove/overflow-text";
import { BranchLabel, ProjectLabel } from "@/components/grove/entity";
import { SessionTimes } from "@/components/grove/fleet/workspace-metrics";
import { workspace } from "@/tests/fixtures/fleet";

const metrics = readFileSync("components/grove/fleet/workspace-metrics.tsx", "utf8");
const overflow = readFileSync("components/grove/overflow-text.tsx", "utf8");

/**
 * What a STATIC render can and cannot say about a marquee, stated once so
 * nobody reads a green suite here as proof the thing moves.
 *
 * It CAN pin the hydration contract, the DOM the browser has to animate, the
 * accessible-name rule, the grid the geometry is solved on, and the absence of
 * monospace. It CANNOT pin motion — no measurement happens without layout, so
 * every assertion below sees the pre-measurement markup on purpose. A complete
 * animation cycle is measured in `tests/e2e/sidebar-sessions.spec.ts`, and that
 * spec is the only evidence the loop actually loops.
 */

describe("the server and the first client render agree, scope or no scope", () => {
  it("renders ONE copy and no separator before anything has been measured", () => {
    const bare = renderToStaticMarkup(<LoopingText>feat/sidebar-navigation</LoopingText>);
    const scoped = renderToStaticMarkup(
      <ScannedTextScope>
        <LoopingText>feat/sidebar-navigation</LoopingText>
      </ScannedTextScope>,
    );

    expect(bare).toBe(scoped);
    expect(scoped).toContain('data-looping="false"');
    expect(scoped).not.toContain("•");
    expect(scoped.match(/feat\/sidebar-navigation/g)).toHaveLength(1);
  });

  it("falls back to a clipped line that fades, never an ellipsis, which is also the reduced-motion state", () => {
    const html = renderToStaticMarkup(<LoopingText>a very long label</LoopingText>);
    expect(html).not.toContain("truncate");
    expect(html).toContain("overflow-hidden");
    expect(readFileSync("app/globals.css", "utf8")).toMatch(/\.looping-text\[data-overflowing="true"\] \{\s*mask-image: linear-gradient\(to right/);
  });

  it("hides every visual clone from the accessibility tree", () => {
    // The clone is client-only, so the RULE is pinned at its source: each
    // duplicate carries `aria-hidden`, and there is exactly one un-hidden copy.
    const clones = overflow.slice(overflow.indexOf("{active ? ("));
    expect(clones).toContain("<span aria-hidden");
    expect(clones).toContain("<span ref={clone} aria-hidden");
  });
});

describe("the motion gates are the requirement, not a fallback", () => {
  it.each([
    ["a reader who asked the system for less motion", "prefers-reduced-motion: reduce"],
    ["a row scrolled out of the rail", "onScreen.has(box)"],
    ["a hidden document — NOT a blurred window", "document.hidden"],
    ["a label nobody is pointing at", "const active = looping && engaged;"],
  ])("stops for %s", (_who, source) => {
    expect(overflow).toContain(source);
  });

  it("moves only while its host is hovered or holds keyboard focus, never at rest", () => {
    // Asked for, 2026-11-20: ambient motion down a whole rail was noise.
    expect(overflow).toContain('box.closest<HTMLElement>("[data-marquee-host]") ?? box');
    expect(overflow).toContain('host.addEventListener("pointerenter", enter)');
    expect(overflow).toContain('host.addEventListener("pointerleave", leave)');
    // Keyboard focus counts; the focus a mouse click leaves behind does not.
    expect(overflow).toContain('host.querySelector(":focus-visible")');
    // A blurred window is still being read, so window blur stays out of it.
    expect(overflow).not.toContain("window.addEventListener(\"blur\"");
    // At rest the label clips (the fade is CSS) and renders no clone.
    expect(overflow).toContain("{active ? (");
    expect(overflow).toContain('!active && "min-w-0 flex-1 overflow-hidden"');
  });

  it("shares one observer pair across every label instead of one timer per row", () => {
    expect(overflow).toContain("let resizeObserver: ResizeObserver | undefined");
    expect(overflow).toContain("let intersectionObserver: IntersectionObserver | undefined");
    // The animation is the browser's, on `transform`, so nothing here ticks.
    expect(overflow).not.toContain("setInterval");
    expect(overflow).toContain("iterations: Infinity");
    expect(overflow).toContain('easing: "linear"');
  });

  it("wraps by exactly one text-plus-separator period, measured rather than assembled", () => {
    expect(overflow).toContain("second.offsetLeft - first.offsetLeft");
    expect(overflow).toContain('const SEPARATOR = " • "');
  });
});

describe("the rail's control row", () => {
  it("holds New workspace and Filter, and no pause button now that nothing moves on its own", () => {
    const tree = readFileSync("components/grove/fleet/fleet-tree.tsx", "utf8");
    const start = tree.indexOf('className="flex items-center gap-1.5"');
    const row = tree.slice(start, tree.indexOf(") : null}", start));
    expect(start).toBeGreaterThan(-1);
    expect(row).toContain("<NewWorkspaceButton");
    expect(row).toContain("<FleetFilterMenu");
    expect(tree).not.toContain("MarqueePauseButton");
  });
});

describe("the shared entity labels keep their behaviour outside the scope", () => {
  it("still announces the kind exactly once, looping or not", () => {
    const html = renderToStaticMarkup(
      <ScannedTextScope>
        <ProjectLabel name="Grove" />
      </ScannedTextScope>,
    );
    expect(html.match(/Project:/g)).toHaveLength(2); // the sr-only word + the wrapper title
    expect(html.match(/>Grove</g)).toHaveLength(1);
  });

  it("leaves the branch label monospace, because only the SIDEBAR dropped it", () => {
    expect(renderToStaticMarkup(<BranchLabel name="main" />)).toContain("font-mono");
  });
});

describe("the session metric ledger", () => {
  const html = renderToStaticMarkup(
    <SessionTimes createdIso={workspace({ id: "sample" }).state.created_at} updatedIso="2026-08-09T00:00:00Z" />,
  );

  it("holds only the age and last update, with no change ledger", () => {
    expect(html).toContain('data-testid="rail-times"');
    for (const gone of ["rail-ledger", "rail-dirty", "rail-added", "rail-removed", "+124"]) {
      expect(html, gone).not.toContain(gone);
    }
  });

  it("keeps the times non-shrinking and outside the marquee", () => {
    expect(html).toMatch(/class="flex shrink-0 items-center gap-1 whitespace-nowrap[^"]*" aria-label="[^"]*" data-testid="rail-times"/);
    expect(html).not.toContain('data-testid="looping-text"');
  });

  it("carries no monospace anywhere", () => {
    expect(html).not.toContain("font-mono");
  });

  it("names each time it shows, because only one of them is the sort key", () => {
    expect(html).toContain("Age: ");
    expect(html).toContain("Last update: ");
    expect(readFileSync("components/grove/fleet/workspace-card.tsx", "utf8")).toContain("updatedIso={lastTranscriptIso(workspace)}");
  });
});
