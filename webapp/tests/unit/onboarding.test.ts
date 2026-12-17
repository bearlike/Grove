import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { DEMO_PROMPTS, ISSUE_OPS_PROMPT, ONBOARDING_STEPS } from "@/components/grove/onboarding/steps";
import {
  DEMO_INBOX_THREAD_ID,
  DEMO_INBOX_THREADS,
  DEMO_STATE,
  DEMO_TURNS,
  demoBoardSnapshot,
  demoInboxList,
} from "@/components/grove/onboarding/demo-workspace";
import { columnOf } from "@/components/grove/fleet/kanban";
import { fleetRows } from "@/components/grove/fleet/filter";
import { code } from "./_source";

/**
 * EVERY TOUR ANCHOR MUST EXIST IN SOURCE. A step whose selector matches nothing
 * renders nothing at all now (`disableWhenSelectorFalsy`) — no throw, no type
 * error, and the tour looks stuck at exactly that step. The anchors are
 * `data-testid`/`data-pill`/`data-slot` attributes owned by OTHER files, so a
 * rename there is what this census catches. Both variants of the diagram step
 * are examined, since only one is ever built for a given fleet.
 */
function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : path.endsWith(".tsx") ? [path] : [];
  });
}

const SOURCE = [...walk("components/grove"), ...walk("components/elements"), ...walk("components/assistant-ui"), ...walk("components/ui")]
  .map((path) => readFileSync(path, "utf8"))
  .join("\n");

/** Literal ids, plus the template ones the rail nav, the pills and the tab strip interpolate. */
const ANCHORS = new Set<string>([
  ...Array.from(SOURCE.matchAll(/data-testid="([a-z-]+)"/g), (match) => match[1]!),
  ...Array.from(SOURCE.matchAll(/data-testid=\{LAUNCH_TESTIDS\.(\w+)\}/g), (match) => `launch-${match[1]!}`),
  ...Array.from(SOURCE.matchAll(/data-slot="([a-z-]+)"/g), (match) => `slot-${match[1]!}`),
  ...Array.from(SOURCE.matchAll(/kind="([a-z]+)"/g), (match) => `pill-${match[1]!}`),
  ...["terminal", "trajectory", "info", "changes", "files", "controls", "notes", "diagram"].map((tab) => `work-panel-tab-${tab}`),
]);

const LAUNCH_VALUES = new Set(
  Array.from(
    readFileSync("components/grove/launch/launch-state.tsx", "utf8").matchAll(/^\s+\w+: "(launch-[a-z-]+)",$/gm),
    (match) => match[1]!,
  ),
);

/** Every attribute a selector names, as census keys. */
function keysOf(selector: string): string[] {
  return [
    ...Array.from(selector.matchAll(/data-testid="([^"]+)"/g), (m) => m[1]!),
    ...Array.from(selector.matchAll(/data-pill="([^"]+)"/g), (m) => `pill-${m[1]!}`),
    ...Array.from(selector.matchAll(/data-slot="([^"]+)"/g), (m) => `slot-${m[1]!}`),
  ];
}

const ALL = ONBOARDING_STEPS;
/** Every selector a stop names: its anchor, what it highlights, what it opens. */
const selectorsOf = (step: (typeof ALL)[number]): string[] => [step.selector, ...(step.highlight ?? []), ...(step.open ? [step.open] : [])];

describe("onboarding steps", () => {
  it("examined the tree", () => {
    expect(ANCHORS.size).toBeGreaterThan(50);
    expect(WORK_PANEL_SOURCE).toContain("work-panel-tab-${value}");
  });

  it.each(ALL.flatMap((step) => selectorsOf(step).map((selector) => [selector, step.title] as const)))(
    "%s anchors a real element (%s)",
    (selector) => {
      const keys = keysOf(selector);
      expect(keys.length, selector).toBeGreaterThan(0);
      for (const key of keys) {
        expect(ANCHORS.has(key) || LAUNCH_VALUES.has(key), `${selector}: ${key} matches nothing`).toBe(true);
      }
    },
  );

  it("the tour walks the demo workspace, never a real one", () => {
    const tour = readFileSync("components/grove/onboarding/onboarding-tour.tsx", "utf8");
    expect(tour).toContain("`/w/${DEMO_WORKSPACE_ID}`");
    expect(tour).not.toContain("sortedFleetRows");
  });

  it("writes the demo into the activity cache on open rather than invalidating it", () => {
    // The daemon streams a full snapshot once, on connect; an invalidate of
    // a query whose interval is off is a no-op, so the demo would only appear
    // after some unrelated reconnect. The write is what makes step 13 render.
    const tour = code("components/grove/onboarding/onboarding-tour.tsx");
    expect(tour).toMatch(/setQueryData<DashboardSnapshotView>\(groveKeys\.activity,[\s\S]*withDemoWorkspace/);
    expect(tour).not.toMatch(/invalidateQueries\(\{ queryKey: groveKeys\.activity \}\)/);
  });

  it("the landing brief and the sample transcript tell one story", () => {
    expect(DEMO_TURNS.turns[0]!.user_text).toContain("issue #412");
    expect(DEMO_TURNS.turns[0]!.user_text).toContain("Grove diagram tools");
    expect(ISSUE_OPS_PROMPT).toContain("issue #412");
    expect(ISSUE_OPS_PROMPT).toContain("Grove diagram tools");
  });

  it("ends with a completion card and changes page once per subject", () => {
    expect(ALL).toHaveLength(15);
    expect(ALL[8]?.demand).toEqual({ kind: "work-tab", tab: "info" });
    expect(ALL.at(-1)?.scene).toBeNull();
    // Landing, then the workspace, then Inbox, then the rail and the board:
    // no route is returned to once left, so the reader never switches context twice.
    const routes = ALL.map((step) => step.route).filter((route, index, all) => route !== all[index - 1]);
    expect(routes).toEqual(["landing", "workspace", "inbox", "any", "fleet"]);
  });

  it("the Inbox stops open a sample thread with an inline decision and file previews", () => {
    const list = demoInboxList(new URLSearchParams());
    expect(list.unread).toBeGreaterThan(0);
    expect(list.conversations!.length).toBeGreaterThanOrEqual(4);
    const thread = DEMO_INBOX_THREADS[DEMO_INBOX_THREAD_ID]!;
    expect(thread.conversation.needs_answer).toBe(true);
    expect(thread.messages!.at(-1)!.inbox?.questions?.length).toBeGreaterThan(0);
    expect(thread.messages!.at(-1)!.files?.length).toBe(2);
  });

  it("highlights the thing a stop talks about, never the tab that leads to it", () => {
    for (const step of ALL) expect(selectorsOf(step).join(" "), step.title).not.toContain("work-panel-tab-");
    // A stop about a menu opens that menu and cuts the hole around both.
    for (const step of ALL.filter((candidate) => candidate.open)) {
      expect(step.highlight, step.title).toContain(step.open);
      expect(step.highlight!.join(" "), step.title).toContain("popover-content");
    }
  });

  it("the sample workspace has artifacts to show, so its section opens", () => {
    expect(DEMO_STATE.artifact_refs!.length).toBeGreaterThan(2);
    expect(new Set(DEMO_STATE.artifact_refs!.map((ref) => ref.kind))).toEqual(new Set(["file", "link"]));
  });

  it("the board stop shows samples only and moves exactly one card a beat", () => {
    const real = { projects: [{ repo_root: "/real", repo_name: "real", cwd: "/real", workspaces: [] }] } as never;
    const columns = (beat: number): string[] => fleetRows(demoBoardSnapshot(real, beat)).map((row) => `${row.workspace.state.id}:${columnOf(row)}`);
    expect(demoBoardSnapshot(real, 0).projects.map((project) => project.repo_name)).toEqual(["sample-healthd"]);
    for (let beat = 0; beat < 20; beat += 1) {
      const before = columns(beat);
      const after = columns(beat + 1);
      expect(after.filter((cell, index) => cell !== before[index])).toHaveLength(1);
    }
    const tour = readFileSync("components/grove/fleet/fleet-board.tsx", "utf8");
    expect(tour).toContain("startViewTransition");
    expect(tour).toContain("prefers-reduced-motion");
  });

  it("ships a light and dark preview for every step before completion", () => {
    const files = readdirSync("public/onboarding/previews");
    for (const { scene } of ALL.slice(0, -1)) {
      expect(files).toContain(`${scene}-light.webp`);
      expect(files).toContain(`${scene}-dark.webp`);
    }
  });

  it("reads standing up: one-line titles, bodies under 300 characters", () => {
    for (const step of ALL) {
      expect(step.title.length, step.title).toBeLessThan(40);
      expect(step.body.length, step.title).toBeLessThan(300);
    }
  });

  it("every landing brief the tour writes is one the reset can recognise and clear", () => {
    const written = ALL.flatMap((step) => (step.demand?.kind === "prompt" ? [step.demand.text] : []));
    expect(written.length).toBeGreaterThan(0);
    for (const text of written) expect(DEMO_PROMPTS).toContain(text);
  });

  it("runs the tour on first visit and keeps Take the tour reachable from the account menu", () => {
    expect(readFileSync("components/grove/onboarding/onboarding-tour.tsx", "utf8")).toContain("hasSeen()");
    const account = readFileSync("components/grove/account/index.tsx", "utf8");
    expect(account).toContain("account-take-tour");
    expect(account).toContain("Take the tour");
    expect(readFileSync("components/grove/launch/launch-surface.tsx", "utf8")).not.toContain("launch-take-tour");
  });
});

const WORK_PANEL_SOURCE = readFileSync("components/grove/workspace/work-panel.tsx", "utf8");
