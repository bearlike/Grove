import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const tree = readFileSync("components/grove/fleet/fleet-tree.tsx", "utf8");
const row = tree.slice(tree.indexOf("function WorkspaceRow("), tree.indexOf("function FleetSkeleton("));
const heading = tree.slice(tree.indexOf("function RailGroupHeading("), tree.indexOf("const WorkspaceRow"));
const list = tree.slice(tree.indexOf("function FleetTree("), tree.indexOf("function NewWorkspaceButton("));

/**
 * The rail row has client-only navigation and menu state, so this focused suite
 * pins its static structural contracts without pretending SSR can exercise them.
 */
describe("flat sidebar workspace rows", () => {
  it("is one mark and a title inside the link: no card, tile, pills or times", () => {
    const link = row.slice(row.indexOf("<Link"), row.indexOf("</Link>"));

    expect(link).toContain("href={`/w/${state.id}`}");
    expect(link).toContain("<LoopingText");
    for (const gone of ["<CardShell", "<AgentMark", "<Badge", "<SessionMetadata", "rail-agent-tile", "rail-context", "fleet-row-phase-mark", "fleet-row-attention-mark"]) {
      expect(row, gone).not.toContain(gone);
    }
    expect(link).not.toContain("<PinIcon");
  });

  it("leads every row with ONE mark: the loader while working, a toned dot, else a bare ring", () => {
    const link = row.slice(row.indexOf("<Link"), row.indexOf("</Link>"));
    // Inside the link and before the title, so titles indent under the heading.
    expect(link.indexOf('data-testid="fleet-row-mark"')).toBeLessThan(link.indexOf("<LoopingText"));
    expect(link).toContain("<WorkingMark />");
    expect(link).toContain("<UnreadDot className={railDotTone(dotTone)} />");
    // Nothing to report is still a mark: the same circle, perimeter only.
    expect(link).toContain('<CircleIcon className="size-2.5 text-content-tertiary opacity-60" />');
    expect(row).toContain('const working = agentState === "working";');
    // A read row keeps its dot only while it is stuck on a permission prompt.
    // "Waiting for you", an error or a finished turn clears once read.
    expect(row).toContain('const blocking = agentState === "blocked";');
    // The hue comes from the one table the overview also reads.
    expect(row).toContain("!blocking && !unread ? null : railTone(agentState, phase);");
    expect(row).not.toContain("needs_attention");
    expect(row).not.toContain("fleet-row-marker");
    expect(row).not.toContain("inset-y-0 left-0 w-1");
  });

  it("keeps the state out of colour alone by naming it in the link's label", () => {
    expect(row).toContain("${attentionLabel(agentState) ?? agentLabel(agentState)}.");
    expect(row).toContain('${pinned ? " Pinned session." : ""}');
    expect(row).toContain("${row.repoName}.");
  });

  it("keeps options a sibling of the link, revealed on hover or focus for a fine pointer only", () => {
    expect(row.indexOf("</Link>")).toBeLessThan(row.indexOf("<DropdownMenuTrigger"));
    expect(row).toContain("<TooltipIconButton");
    expect(row).toContain("Workspace options");
    expect(row).toContain("[@media(pointer:fine)]:opacity-0 [@media(pointer:fine)]:group-hover:opacity-100 [@media(pointer:fine)]:group-focus-within:opacity-100");
    // Touch has no hover, so the button is never hidden there.
    expect(row).not.toMatch(/"opacity-0/);
    expect(tree).toContain("min-h-[28px] min-w-[28px]");
    expect(tree).toContain("[@media(pointer:coarse)]:min-h-11");
  });

  it("uses a row tooltip for the overview, opened beside the row", () => {
    expect(row.match(/<TooltipTrigger asChild>/g)).toHaveLength(1);
    expect(row).toMatch(/<TooltipContent\s+side="right"/);
    expect(row).toContain("<SessionOverview workspace={row.workspace} project={row.repoName} unread={unread} />");
  });

  it("steps the fill by interaction state: rest bare, hover between, selected full", () => {
    const css = readFileSync("app/globals.css", "utf8");
    const ladder = css.slice(css.indexOf(".rail-row {"), css.indexOf("/* The shelf TUCKS UNDER"));

    expect(row).toContain('data-selected={active ? "true" : "false"}');
    expect(ladder).toMatch(/^\.rail-row \{\s*border-radius: var\(--radius-md\);\s*background-color: var\(--surface-selected\);\s*\}/);
    expect(ladder).toMatch(/\.rail-row\[data-selected="false"\] \{\s*background-color: transparent;/);
    expect(ladder).toMatch(
      /\.rail-row\[data-selected="false"\]:hover,\s*\.rail-row\[data-selected="false"\]:focus-within \{\s*background-color: color-mix\(in oklab, var\(--surface-selected\) 45%, var\(--surface-rail\)\);/,
    );
    // The ladder keys on interaction only — never on what a row reports.
    expect(ladder).not.toMatch(/data-(attention|phase|status|state)=/);
    // The link must not paint its own fill over the row's ladder.
    expect(tree.slice(tree.indexOf("const ROW_STATES"), tree.indexOf("function RailGroupHeading("))).not.toContain("hover:bg-");
  });

  it("draws every row title in one tone, idle or not, while still marking idle rows", () => {
    expect(row).toContain("const quiet = dormant && !active && !working && dotTone === null;");
    expect(row).toContain('<LoopingText className="min-w-0 flex-1 text-sm text-content-primary">');
    expect(tree).toContain("const DORMANT_AFTER_MS = 60 * 60 * 1000;");
    // One clock for the list, not one interval per row.
    expect(row).not.toContain("useNow(");
    expect(tree).toContain("lastTranscriptIso(row.workspace) ?? row.workspace.state.created_at");
  });

  it("starts the title's marquee from the whole row, not only from the text", () => {
    expect(row).toContain("data-marquee-host");
  });

  it("keeps the skeleton in the row's one-line shape", () => {
    const skeleton = tree.slice(tree.indexOf("function FleetSkeleton("));

    expect(skeleton).not.toContain("<CardShell");
    expect(skeleton).toContain('<Skeleton className={cn("h-4", width)} />');
  });
});

describe("one hue per claim, on the dot and in the overview alike", () => {
  it("is red only for a stuck or failed agent, and otherwise the phase's hue", async () => {
    const { phaseTone, railDotTone, railTextTone, railTone } = await import("@/components/grove/fleet/tokens");
    const build = { phase: "build", blocked: false } as const;

    expect(railTone("blocked", build)).toBe("attention");
    expect(railTone("error", null)).toBe("attention");
    // "Waiting for you" is nearly always a finished turn: never red.
    expect(railTone("waiting", build)).toBe("progress");
    expect(railTone("waiting", { phase: "handoff", blocked: false })).toBe("done");
    expect(railTone("idle", { phase: "verify", blocked: true })).toBe("blocked");
    expect(railTone("idle", null)).toBe("progress");
    expect(phaseTone(build)).toBe(railTone("idle", build));
    // The dot's fill and the overview's text are the same token for every tone.
    for (const tone of ["attention", "blocked", "done", "progress"] as const) {
      expect(railDotTone(tone)).toBe(`fill-${railTextTone(tone).slice(5)} ${railTextTone(tone)}`);
    }
  });

  it("paints the overview from that table, never from a colour chosen at the call site", () => {
    const overview = readFileSync("components/grove/fleet/session-overview.tsx", "utf8");
    expect(overview).toContain("railTextTone(phaseTone({ phase, blocked }))");
    expect(overview).toContain('railTone(agent, phase) === "attention" && railTextTone("attention")');
    expect(overview).not.toMatch(/"text-(?:destructive|warning|success|info)"/);
  });
});

describe("the rail's project group heading", () => {
  it("folds its group from the name and launches a workspace in that project from the plus", () => {
    expect(heading).toContain("aria-expanded={open}");
    expect(heading).toContain("<Link href={launch.href}");
    expect(list).toContain("<ProjectLabel name={group.repoName} />");
    expect(list).toContain('launch={{ href: workspaceLaunchHref(projects, group.rows[0].workspace.state.id) ?? "/", label: `New workspace in ${group.repoName}` }}');
    expect(list).toContain("data-open={open} inert={!open}");
  });

  it("is medium weight in the rows' colour, as the references draw section headings", () => {
    expect(heading).toContain("font-medium text-content-primary");
  });

  it("carries no count and no second action", () => {
    expect(heading).not.toContain("workspaceCountLabel");
    expect(heading.match(/<TooltipIconButton/g)).toHaveLength(1);
  });
});
