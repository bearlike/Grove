import type { OnboardingDemand } from "./onboarding-store";

/** A stop points at a real control. The onboarding census checks every selector. */
export interface OnboardingStep {
  readonly selector: string;
  readonly title: string;
  readonly body: string;
  /** The completion card links to Issues instead of showing a demo capture. */
  readonly scene: string | null;
  readonly route: "landing" | "fleet" | "workspace" | "inbox" | "any";
  /** The page stages the file, writes the brief or picks a tab. */
  readonly demand?: OnboardingDemand;
  readonly position?: "top" | "right" | "bottom" | "left" | "center";
  /** Use the union of these rectangles when present, otherwise the anchor. */
  readonly highlight?: readonly string[];
  /** Open this menu for the duration of the stop. */
  readonly open?: string;
  /** Extra room around the hole in horizontal and vertical pixels. */
  readonly padding?: readonly [number, number];
}

export const SAMPLE_IMAGE_NAME = "tour-sample-annotated-photo.webp";
export const SAMPLE_IMAGE_URL = "/onboarding/tour-sample-annotated-photo.webp";

/** The sample workspace's transcript answers the same brief the tour types. */
export const ISSUE_OPS_PROMPT =
  "Work issue #412: attach it, open a draft PR that closes it, and sketch the request flow as a draw.io diagram with the Grove diagram tools so we can edit it together.";
export const DEMO_PROMPTS: readonly string[] = [ISSUE_OPS_PROMPT];

const OPEN_MENU = '[data-slot="model-selector-content"], [data-slot="popover-content"]';
const WORK_PANEL = '[data-testid="work-panel"]';
const COMPOSER = '[data-testid="launch-composer"]';

export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
  {
    selector: COMPOSER,
    route: "landing",
    position: "left",
    padding: [28, 10],
    scene: "welcome",
    title: "Welcome to Grove",
    body: "Start with a task. Grove gives your coding agent a workspace with its own terminal and a place to edit your code.",
  },
  {
    selector: '[data-testid="launch-input"]',
    route: "landing",
    demand: { kind: "prompt", text: ISSUE_OPS_PROMPT },
    scene: "brief",
    title: "Write the brief",
    body: "Describe the change and how to check it. Press Enter to send or Shift+Enter for a new line.",
  },
  {
    selector: '[data-pill="project"]',
    route: "landing",
    open: '[data-pill="project"]',
    highlight: ['[data-pill="project"]', OPEN_MENU],
    position: "right",
    scene: "project",
    title: "Pick the project",
    body: "Choose the repository under Project. Use Placement to work in the current checkout or create a separate worktree.",
  },
  {
    selector: '[data-pill="model"]',
    route: "landing",
    open: '[data-pill="model"]',
    highlight: ['[data-pill="model"]', OPEN_MENU],
    position: "right",
    scene: "agent",
    title: "Choose the agent and model",
    body: "Pick an agent, then choose a model from that agent’s list. You can also change the profile or reasoning effort when available.",
  },
  {
    selector: '[data-pill="runtime"]',
    route: "landing",
    highlight: ['[data-pill="runtime"]', '[data-pill="project"]'],
    position: "left",
    scene: "runtime",
    title: "Choose where to run",
    body: "Pick a host, container or remote node for the agent. Check the model before you send.",
  },
  {
    // Keep the card mounted while the sample loads. The editor takes over the
    // highlight as soon as it has a rectangle, even on a slow connection.
    selector: COMPOSER,
    highlight: ['[data-testid="annotation-pane"], [data-testid="annotation-expanded"]'],
    route: "landing",
    position: "left",
    demand: { kind: "annotate" },
    scene: "annotate",
    title: "Attach and annotate",
    body: "Drop a file or paste a screenshot into the brief. Select the pencil on an image to mark it with arrows, boxes or notes.",
  },
  {
    selector: '[data-testid="launch-input"]',
    route: "landing",
    demand: { kind: "prompt", text: ISSUE_OPS_PROMPT },
    position: "left",
    scene: "issue",
    title: "Link a ticket to the work",
    body: "Ask the agent to attach an issue and post progress there. This sample brief also asks for a draft PR and a diagram.",
  },
  {
    selector: '[data-testid="transcript"]',
    route: "workspace",
    demand: { kind: "pane", view: "split" },
    highlight: ['[data-testid="transcript"]', '[data-testid="workspace-page"] [data-slot="composer-bar"]'],
    position: "right",
    scene: "thread",
    title: "Transcript and steering",
    body: "Follow the sample agent’s edits and tool calls here. If you reply during a turn, your message waits until the turn ends.",
  },
  {
    selector: WORK_PANEL,
    route: "workspace",
    position: "left",
    demand: { kind: "work-tab", tab: "info" },
    scene: "task",
    title: "Task, tickets and artifacts",
    body: "Check the agent’s phase and checklist in Info. Open a linked ticket or select an artifact to read the plan it produced.",
  },
  {
    selector: WORK_PANEL,
    route: "workspace",
    position: "left",
    demand: { kind: "work-tab", tab: "diagram" },
    scene: "diagram",
    title: "Draw with the agent",
    body: "Ask for a flowchart or mockup in draw.io. You can edit the same diagram and the agent can read your changes on its next turn.",
  },
  {
    selector: '[data-testid="mail-index"]',
    route: "inbox",
    position: "right",
    scene: "inbox",
    title: "Agent mail, on your schedule",
    body: "Agents can send updates and questions to your Inbox. Read them when you’re ready or use Compose to contact a live workspace.",
  },
  {
    selector: '[data-testid="mail-reader"]',
    route: "inbox",
    position: "left",
    scene: "reply",
    title: "Decisions and files in one thread",
    body: "Preview the attached plan before you decide. Choose an answer or write a reply to send it back to the workspace.",
  },
  {
    selector: '[data-testid="rail-project-context"]',
    route: "any",
    position: "right",
    open: '[data-testid="rail-project-context"]',
    highlight: ['[data-testid="rail-project-context"]', OPEN_MENU, '[data-testid="fleet-tree"]'],
    scene: "rail",
    title: "Projects and workspaces",
    body: "Filter the sidebar and Fleet by project. Hover over a workspace to see its branch, status and usage.",
  },
  {
    selector: '[data-testid="fleet-dashboard"]',
    route: "fleet",
    position: "center",
    scene: "board",
    title: "The board",
    body: "Fleet moves each sample workspace as its agent reports a new phase. You can replay the tour from your account menu.",
  },
  {
    selector: '[data-testid="fleet-dashboard"]',
    route: "fleet",
    position: "center",
    scene: null,
    title: "You’re all set!",
    body: "Thanks for trying Grove. If you find a bug or have a feature request, please open an issue on GitHub.",
  },
];
