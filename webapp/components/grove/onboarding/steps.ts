import type { OnboardingDemand } from "./onboarding-store";

/**
 * One stop on the tour. `selector` is a CSS selector against a `data-testid`,
 * `data-pill` or `data-slot` that already exists on the page — the tour adds
 * no anchors of its own, so a surface renamed under it fails the source census
 * in `tests/unit/onboarding.test.ts` rather than silently pointing at nothing.
 */
export interface OnboardingStep {
  readonly selector: string;
  readonly title: string;
  readonly body: string;
  /** Which page the anchor lives on; the bridge navigates there before the step shows. */
  readonly route: "landing" | "fleet" | "workspace" | "any";
  /** Asked of the page BEFORE this step is shown — stage a file, write a brief, pick a tab. */
  readonly demand?: OnboardingDemand;
  readonly position?: "top" | "right" | "bottom" | "left" | "center";
  /**
   * Everything the hole must cover, when the stop is about more than its
   * anchor: an open menu beside its trigger, two sections of one tab. The hole
   * is the union of these rectangles.
   */
  readonly highlight?: readonly string[];
  /** A popover trigger the tour clicks open for this stop and closes on leaving it. */
  readonly open?: string;
  /** Extra room around the hole, `[horizontal, vertical]` px, where the default 6 reads as cramped. */
  readonly padding?: readonly [number, number];
}

export const SAMPLE_IMAGE_NAME = "tour-sample-annotated-photo.webp";
export const SAMPLE_IMAGE_URL = "/onboarding/tour-sample-annotated-photo.webp";

/**
 * The landing brief the tour writes. It is the SAME ask the sample workspace's
 * transcript answers once the tour opens it — attach the ticket, open the PR, and
 * sketch the flow as a Grove diagram — so the reader sees a request here and
 * its outcome there, rather than two unrelated stories.
 */
export const ISSUE_OPS_PROMPT =
  "Work issue #412: attach it, open a draft PR that closes it, and sketch the request flow as a draw.io diagram with the Grove diagram tools so we can edit it together.";
/** Every brief the tour writes on the landing page, so the page can tell its own words from the user's. */
export const DEMO_PROMPTS: readonly string[] = [ISSUE_OPS_PROMPT];

/** Whichever launch or rail menu the tour has clicked open: one is open at a time. */
const OPEN_MENU = '[data-slot="model-selector-content"], [data-slot="popover-content"]';
const WORK_PANEL = '[data-testid="work-panel"]';

/**
 * The tour, in reading order and with ONE change of page per subject: the
 * launch composer, then the sample workspace that brief produced, then the
 * rail, then the board. Titles are one line and bodies are two sentences at
 * most: a tour is read standing up.
 *
 * Thirteen stops, by budget. A stop highlights the WHOLE thing it talks
 * about — the open menu, the section, the panel — never the tab that leads to
 * it, and related controls share one stop rather than taking one each.
 */
export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
  {
    selector: '[data-testid="launch-composer"]',
    route: "landing",
    position: "bottom",
    padding: [28, 10],
    title: "Welcome to Grove",
    body:
      "Every task gets its own workspace: a git worktree, a terminal and a coding agent, on this host, in a container or on a remote node. This composer is where one starts.",
  },
  {
    selector: '[data-testid="launch-input"]',
    route: "landing",
    demand: { kind: "prompt", text: ISSUE_OPS_PROMPT },
    title: "Write the brief",
    body:
      "Describe the work in plain language. Enter sends; Shift+Enter breaks a line. The expand control under the bar gives a long brief a whole dialog.",
  },
  {
    selector: '[data-pill="project"]',
    route: "landing",
    open: '[data-pill="project"]',
    highlight: ['[data-pill="project"]', OPEN_MENU],
    position: "right",
    title: "Pick the project",
    body:
      "The repository the workspace is cut from. The directory pill beside it chooses where the agent starts inside it.",
  },
  {
    selector: '[data-pill="agent"]',
    route: "landing",
    open: '[data-pill="agent"]',
    highlight: ['[data-pill="agent"]', OPEN_MENU],
    position: "right",
    title: "Choose the agent",
    body: "Claude Code, Codex or another configured roster entry. Each carries its own model catalog.",
  },
  {
    selector: '[data-pill="runtime"]',
    route: "landing",
    highlight: ['[data-pill="branch"]', '[data-pill="runtime"]', '[data-pill="model"]'],
    title: "Placement, runtime and model",
    body:
      "Placement: the current checkout, or an isolated worktree on a new or existing branch. Runtime: this host, the project's container, or a remote node. Model: the agent's default unless you override it.",
  },
  {
    selector: '[data-testid="annotation-pane"]',
    route: "landing",
    position: "left",
    demand: { kind: "annotate" },
    title: "Attach and annotate",
    body:
      "Any file rides along with the brief: pick it, drop it or paste a screenshot. The pencil on a staged image opens it here, so you can draw arrows, boxes and notes on what you mean.",
  },
  {
    selector: '[data-testid="launch-input"]',
    route: "landing",
    demand: { kind: "prompt", text: ISSUE_OPS_PROMPT },
    title: "Tickets and diagrams, in one ask",
    body:
      "Name an issue or pull request, here or in any later message, and the agent attaches it: its status shows on Info and Grove posts progress back to the ticket. Ask for a diagram and you edit it together.",
  },
  {
    selector: '[data-testid="transcript"]',
    route: "workspace",
    demand: { kind: "pane", view: "split" },
    highlight: ['[data-testid="transcript"]', '[data-testid="workspace-page"] [data-slot="composer-bar"]'],
    position: "right",
    title: "Transcript and steering",
    body:
      "A sample workspace working that brief. Every turn, tool call and edit lands here as it happens; reply below to steer. Sent mid-turn, a message queues and is delivered when the turn ends.",
  },
  {
    selector: WORK_PANEL,
    route: "workspace",
    position: "left",
    demand: { kind: "work-tab", tab: "changes" },
    title: "The work panel",
    body:
      "Changes and Files are the diff against the base branch. Terminal is the agent's live pane, and Controls holds lifecycle, the attach command, sharing, skills and MCP servers.",
  },
  {
    selector: '[data-testid="task-card"]',
    route: "workspace",
    position: "left",
    demand: { kind: "work-tab", tab: "info" },
    highlight: ['[data-testid="task-card"]', '[data-testid="tickets-card"]', '[data-testid="artifacts-card"]'],
    title: "Task, tickets and artifacts",
    body:
      "Task is the agent's own phase and checklist. Tickets are the issues and pull requests it attached, each with its state. Artifacts are what it handed back: ask for a plan, PDF, CSV, image or link and it opens here in one click.",
  },
  {
    selector: WORK_PANEL,
    route: "workspace",
    position: "left",
    demand: { kind: "work-tab", tab: "diagram" },
    title: "Draw with the agent",
    body:
      "The agent was asked for a sketch and opened this draw.io editor with Grove's diagram tools. Drag a box: the agent reads your edit on its next turn. Ask for flows or UI mockups the same way.",
  },
  {
    selector: '[data-testid="rail-project-context"]',
    route: "any",
    position: "right",
    open: '[data-testid="rail-project-context"]',
    highlight: ['[data-testid="rail-project-context"]', OPEN_MENU, '[data-testid="fleet-tree"]'],
    title: "Projects and workspaces",
    body:
      "Scope the rail and the fleet to one repository, or see everything. Below, every live workspace sits under its project with a mark for what it reports; hover a row for status, usage and branch.",
  },
  {
    selector: '[data-testid="fleet-dashboard"]',
    route: "fleet",
    position: "center",
    title: "The board",
    body:
      "Fleet lays every workspace on a board, one column per phase, and a card moves as its agent reports: these are samples. That is the tour; take it again from the account menu.",
  },
];
