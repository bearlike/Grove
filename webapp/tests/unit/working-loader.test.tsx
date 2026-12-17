import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { WorkingLoader, WorkingMark } from "@/components/grove/working-loader";

/**
 * The loader's own markup, plus the one thing about it that is a CONTRACT
 * rather than a look: it renders only while the agent is working, and that
 * gate lives in `transcript.tsx`.
 *
 * The gate is checked as a SOURCE census rather than by rendering the footer.
 * `ThreadPane` needs a live assistant-ui runtime, a react-query client and a
 * resolved workspace, so there is no `node`-environment artifact to inspect —
 * the same reason `displayed-defaults.test.ts` and `launch-control-row.test.ts`
 * read source. Mutation-tested both ways: dropping `working &&` from the footer
 * turns the first assertion red, and removing the `working` field from
 * `GroveThreadState` turns the second red.
 */
const TRANSCRIPT = "components/grove/workspace/transcript.tsx";
const RUNTIME = "lib/grove/runtime/thread.ts";

async function source(path: string): Promise<string> {
  const { readFile } = await import("node:fs/promises");
  return readFile(new URL(`../../${path}`, import.meta.url), "utf8");
}

describe("WorkingLoader", () => {
  it("labels itself Working and announces politely", () => {
    const html = renderToStaticMarkup(<WorkingLoader />);

    expect(html).toContain('data-testid="working-loader"');
    expect(html).toContain('data-slot="working-loader"');
    expect(html).toContain("Working");
    // A courtesy report, never an interruption — the same contract
    // `SendingEcho` states one sibling above it in the footer.
    expect(html).toContain('role="status"');
  });

  it("draws a bare 4x4 matrix scored by position in the stylesheet", () => {
    const html = renderToStaticMarkup(<WorkingLoader />);

    // Decorative: the wrapper carries the status, and the sixteen bare cells
    // carry no inline timings — `globals.css` scores every cell by `:nth-child`.
    expect(html).toMatch(/aria-hidden="true" class="working-matrix">(?:<span><\/span>){16}<\/div>/);
    expect(html).not.toContain("--wave");
  });

  it("holds one frame on the server, so hydration has nothing to disagree about", () => {
    // Every cell's opacity is a pure function of `tick`, which starts at 0 and
    // only moves in an effect. A server render that animated would produce
    // markup the first client render could not reproduce — the same rule
    // `relative-time.tsx` follows for the clock.
    expect(renderToStaticMarkup(<WorkingLoader />)).toBe(
      renderToStaticMarkup(<WorkingLoader />),
    );
  });

  it("is mounted only while the agent is working, carrying the native step", async () => {
    const transcript = await source(TRANSCRIPT);

    expect(transcript).toMatch(/working \? \(\s*<WorkingLoader operation=\{operation\}/);
  });

  it("names a native step instead of the bare word, without a live region ticking", () => {
    const html = renderToStaticMarkup(
      <WorkingLoader operation={{ kind: "compacting", started_at: "2026-09-23T19:04:27Z" }} />,
    );

    expect(html).toContain('data-operation="compacting"');
    expect(html).toContain('aria-label="Compacting context"');
    // The label ticks every second once mounted; a polite region would
    // re-announce each tick, so it is switched off and named instead.
    expect(html).toContain('aria-live="off"');
    // Server markup holds the plain word: the clock starts only after mount,
    // so hydration has nothing to disagree about.
    expect(html).toContain("Working");
  });

  it("stays an ordinary polite status when the agent is plainly generating", () => {
    const html = renderToStaticMarkup(<WorkingLoader />);

    expect(html).not.toContain("aria-live");
    expect(html).not.toContain("data-operation");
  });

  it("reads the agent's working state, which already folds in sub-agents", async () => {
    const runtime = await source(RUNTIME);

    // One derivation, two consumers (the loader and the interrupt). A second
    // read of `activity.state` anywhere would be the drift this pins against.
    expect(runtime).toContain("working: agentIsWorking(snapshot, workspaceId, sessionId)");
    expect(runtime.match(/agentIsWorking\(/g)).toHaveLength(2);
  });

  it("sizes the matrix off the label's own ramp step, at the theme boundary", async () => {
    const css = await source("app/globals.css");

    // The cell and the gap both ride `--text-sm`, the step the label reads, so
    // the mark and its word scale together. NOT `em`: `text-sm` is on the
    // LABEL, the grid's sibling, so an em on the grid resolves against the root.
    // Whole pixels: a fractional cell or gap rounds unevenly from one column
    // to the next and the grid stops being symmetrical.
    expect(css).toMatch(/grid-template-columns: repeat\(4, round\(calc\(var\(--text-sm\) \* 0\.25\), 1px\)\);/);
    expect(css).toMatch(/gap: round\(calc\(var\(--text-sm\) \* 0\.17\), 1px\);/);

    // And never repaired at the call site: `lint:styling` forbids it.
    const loader = await source("components/grove/working-loader.tsx");
    expect(loader).not.toMatch(/\bsize-\d/);
  });

  it("animates on CSS alone: no timer, and opacity only", async () => {
    const loader = await source("components/grove/working-loader.tsx");
    const css = await source("app/globals.css");

    // The one interval left is the step label's second clock. The matrix has
    // none, so a rail of working rows re-renders nothing to keep moving.
    expect(loader.match(/setInterval\(/g)).toHaveLength(1);
    expect(loader).not.toContain("matchMedia");

    // Opacity and nothing else across every voice: a cell that scaled or moved
    // landed between pixels and drew soft, and reduced motion would need a
    // second animation.
    const voices = [...css.matchAll(/@keyframes working-wave(?:-[a-z]+)? \{[\s\S]*?\n\}/g)].map((match) => match[0]);
    expect(voices).toHaveLength(5);
    for (const voice of voices) {
      expect(voice).toContain("opacity");
      expect(voice).not.toMatch(/\b(scale|transform|translate|width|height|top|left|margin|background)/);
    }

    // Every one of the sixteen cells has a scored arrival and peak, and every
    // voice duration divides the 6s six-bar phrase cleanly.
    const scored = [...css.matchAll(/\.working-matrix > :nth-child\((\d+)\) \{ --at: (\d+)ms; --peak: ([0-9.]+);/g)];
    expect(scored.map((match) => Number(match[1]))).toEqual(Array.from({ length: 16 }, (_, index) => index + 1));
    expect(css).toContain("animation: working-wave 1s");
    expect(css).toContain("animation-duration: 2s;");
    expect(css).toContain("animation-duration: 3s;");
    expect(loader).toContain("animation.startTime = 0");
    // On mount and again whenever the browser restarts the animation, or a
    // row revealed after mount runs on its own clock.
    expect(loader).toContain("ref={inPhase}");
    expect(loader).toContain("onAnimationStart={(event) => inPhase(event.currentTarget)}");
  });

  it("opens the front at the centre and lands it on the corners", async () => {
    const css = await source("app/globals.css");
    const at = new Map(
      [...css.matchAll(/\.working-matrix > :nth-child\((\d+)\) \{ --at: (\d+)ms;/g)].map((m) => [Number(m[1]), Number(m[2])]),
    );
    const ring = (cells: number[]) => cells.map((cell) => at.get(cell)!);
    const core = ring([6, 7, 10, 11]);
    const edge = ring([2, 3, 5, 8, 9, 12, 14, 15]);
    const corners = ring([1, 4, 13, 16]);

    expect(Math.max(...core)).toBeLessThan(Math.min(...edge));
    expect(Math.max(...edge)).toBeLessThan(Math.min(...corners));
    // A hesitation's after-glint (ending at 97.67% of 3s = 2,930ms) must finish inside its 1s bar.
    const hesitate = css.match(/\.working-matrix > :is\((.+)\) \{\n  animation-name: working-wave-hesitate;/)!;
    for (const cell of hesitate[1].matchAll(/nth-child\((\d+)/g)) {
      expect(at.get(Number(cell[1]))).toBeLessThanOrEqual(310);
    }
  });

  it("reserves the rail row's trailing column for the options button while it shows", async () => {
    const rail = await source("components/grove/fleet/fleet-tree.tsx");

    // The trailing target is 28px at `right-0.5` (2px) = the row's last 30px;
    // the link reserves `pr-10` (40px) so a long title never runs under it.
    const link = rail.slice(rail.indexOf("<Link", rail.indexOf("function WorkspaceRow(")), rail.indexOf("</Link>", rail.indexOf("function WorkspaceRow(")));
    expect(link).toMatch(/group-hover:pr-10\b/);
    expect(rail).toContain('const TRAILING = "absolute inset-y-0 right-0.5 my-auto"');
  });

  it("drops the word in the rail but keeps the accessible name", () => {
    const html = renderToStaticMarkup(<WorkingMark />);

    expect(html).toContain('data-testid="working-mark"');
    expect(html).toContain('aria-label="Working"');
    // The 28px title band is all workspace name; the word would crowd it, so
    // the accessible name comes from the wrapper.
    expect(html).not.toMatch(/>Working</);
    expect(html).not.toContain("shimmer");
  });

  it("marks a working row in the rail, and only a working one", async () => {
    const rail = await source("components/grove/fleet/fleet-tree.tsx");

    // The row's leading mark, gated on the row's own agent state: while it
    // works the loader REPLACES the dot.
    expect(rail).toContain('const working = agentState === "working";');
    expect(rail).toMatch(/\{working \? \(\s*<WorkingMark \/>/);
  });
});

describe("WorkingLoader live step", () => {
  it("opens the live stream only for a native workspace, and only while working", async () => {
    // The stream's lifetime IS the feature's cost: the first viewer turns the
    // worker's publishing on. A terminal workspace has nothing to watch, and
    // the loader only mounts while the agent works.
    const transcript = await source(TRANSCRIPT);
    expect(transcript).toMatch(/working \? \(\s*<WorkingLoader[^>]*liveWorkspaceId=\{native \? workspaceId : null\}/);
  });

  it("server-renders the plain word, never a step it has not received", () => {
    const html = renderToStaticMarkup(<WorkingLoader liveWorkspaceId={"a".repeat(32)} />);
    expect(html).toContain("Working");
    expect(html).not.toContain("data-step");
  });
});
