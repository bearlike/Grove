import { existsSync, readFileSync } from "node:fs";

import { code } from "./_source";
import { describe, expect, it } from "vitest";

import { RAIL_WIDTH } from "@/components/grove/shell/rail-width";
import { shellTransition } from "@/components/grove/shell/shell-motion";

/**
 * SOURCE assertions, deliberately — these are Tailwind classes on JSX
 * elements, not exported constants, so there is nothing pure to import and
 * unit-test. The contract worth pinning is structural: which literal widths
 * exist at all, whether two files that must agree on a number actually do,
 * and whether a line of chrome carries the elements the design review named.
 * Same style as `transcript-parts.test.tsx`'s port assertions, for the same
 * reason: there is no rendered artifact that proves an absence or a
 * cross-file agreement.
 */
const shell = readFileSync("components/grove/shell/app-shell.tsx", "utf8");
const sidebar = readFileSync("components/grove/shell/app-sidebar.tsx", "utf8");
const header = readFileSync("components/grove/shell/shell-header.tsx", "utf8");
const fleetTree = readFileSync("components/grove/fleet/fleet-tree.tsx", "utf8");
const workPanel = readFileSync("components/grove/workspace/work-panel.tsx", "utf8");
const css = readFileSync("app/globals.css", "utf8");

describe("the desktop rail shares one readable measure", () => {
  it("uses 20.944rem, approximately 268px at the desktop density root", () => {
    // The measure moved OUT of this file when a second rail appeared (the
    // public share view), so the width is now asserted at its single source
    // and the shell is only checked for using it. Asserting the old literal
    // here would pin the spelling of a call site rather than the measure.
    expect(RAIL_WIDTH).toBe("w-[20.944rem]");
    expect(shell).toContain('collapsed ? "w-0" : RAIL_WIDTH');
    expect(shell).not.toContain("w-65");
    expect(shell).not.toContain('"w-82"');
  });

  it("collapsed, the rail slides fully away and its content keeps its width", () => {
    expect(shell).toContain('collapsed && !peek && "pointer-events-none opacity-0"');
    expect(shell).toContain("inert={collapsed && !peek}");
    // Peek floats the rail over the page as a panel without widening the slot.
    expect(shell).toContain('peek && "rail-peek"');
    expect(shell).toContain("<RailToggle />");
  });
});

describe("the mobile sheet takes the complete viewport width when expanded", () => {
  it("is not pinned to the desktop rail's measure", () => {
    expect(shell).not.toMatch(/SheetContent[^>]*w-65/);
    expect(shell).not.toMatch(/<SheetContent[^>]*w-8\d/);
    expect(shell).not.toMatch(/<SheetContent[^>]*w-9\d/);
  });

  it("sets w-full and overrides the vendored sm:max-w-sm cap", () => {
    expect(shell).toContain('className="flex w-full flex-col p-0 sm:max-w-none"');
  });
});

/**
 * #57 — the mobile sheet gave the rail near-full viewport width, but the
 * fleet list inside it stayed pinned to the DOCKED rail's own width, which a
 * pixel-for-pixel duplicate of the aside's width had baked in. That produced
 * both symptoms the report named at once: empty space past the docked measure,
 * and rows still truncating as if the column really were only that wide.
 *
 * The fix removes the duplicate literal rather than re-deriving it per
 * context: `w-full` cannot drift from its parent, so it is correct on the
 * docked aside AND inside the sheet (the viewport) by construction, with
 * nothing to keep in sync by hand. That is also why the rail's two widenings
 * needed no change here at all.
 */
describe("the fleet list fills whichever container renders it (#57)", () => {
  it("carries no fixed pixel width of its own", () => {
    // IMPORTED rather than regexed out of the shell, so this assertion cannot
    // go stale the next time the rail is widened — which is exactly the drift
    // that produced #57 in the first place. It used to derive the value from
    // `app-shell.tsx`'s source text; now that the measure has its own module
    // the test reads the same export the components do, which is strictly
    // better: the previous form silently passed `undefined` into the
    // assertions below the moment the call site's spelling changed.
    expect(fleetTree).not.toContain(`"${RAIL_WIDTH}`);
    expect(fleetTree).not.toContain("RAIL_WIDTH");
    expect(fleetTree).not.toMatch(/collapsed \? "w-12/);
  });

  it("is w-full in both the collapsed and expanded states", () => {
    // Asserted as the two class strings rather than one concatenated
    // expression: the formatter is free to wrap the ternary across lines, and
    // the contract is what each state renders, not where the line breaks.
    expect(fleetTree).toContain('"w-full overflow-hidden px-2 pt-1 [@media(pointer:coarse)]:px-0.5"');
    expect(fleetTree).toContain(': "w-full overflow-x-hidden overflow-y-auto p-4 pr-[calc(1rem-6px)] [scrollbar-gutter:stable]"');
  });
});

describe("the rail and workspace header are independently sized chrome", () => {
  it("shares the header band without a top-only shell inset", () => {
    // The gutter is the theme's `shell-stage`, never spacing utilities here.
    expect(shell).not.toContain("px-2 pb-2 md:pl-0");
    expect(shell).toContain("shell-stage flex h-full min-w-0 flex-1 flex-col overflow-hidden");
    expect(sidebar).toContain('"workspace-header shell-rail-band flex shrink-0 items-center gap-2"');
    // The fixed rail toggle replaced the brand mark; the band keeps its slot.
    expect(sidebar).not.toContain("<BrandMark");
    expect(sidebar).toContain("<RailToggleSlot />");
  });

  it("fits native 24px controls inside the shell band", () => {
    expect(header).toContain('workspace-header');
    expect(css).toMatch(/\.workspace-header\s*\{\s*min-height: var\(--shell-band\)/);
    expect(header).not.toContain("h-12");
    expect(header).toContain("size-6 min-h-[24px] min-w-[24px]");
    // The coarse-pointer height is the token's, not a second number per band.
    expect(header).not.toContain("[@media(pointer:coarse)]:h-14");
  });

  it("the header line keeps the toggle's slot while the rail is away, the title and nothing portalled in", () => {
    expect(header).toContain("{collapsed ? <RailToggleSlot /> : null}");
    expect(sidebar).toContain('data-testid="shell-sidebar-toggle"');
    expect(header).toMatch(/\{title \?\? sectionFor\(pathname\)\.label\}/);
  });
});

describe("workspace search is an explicit dialog, not a persistent rail field", () => {
  it("keeps the native search input accessible inside the one shell-owned palette", () => {
    const palette = readFileSync("components/grove/fleet/fleet-palette.tsx", "utf8");
    expect(palette).toContain('aria-label="Search workspaces"');
    expect(palette).toContain('placeholder="Search workspaces"');
    expect(palette).toContain("shouldFilter={false}");
  });

  it("leaves the rail action row free of a persistent search input", () => {
    expect(fleetTree).not.toContain("ThreadListSearch");
    expect(fleetTree).toContain("FleetFilterMenu");
  });
});

/**
 * The rail's contents used to begin 8px from each of its edges and run at a
 * 2px rhythm, which is what "too close to either side" and "no structural
 * hierarchy" measured as. Three separate rules now govern it, and each one is
 * pinned here because they are Tailwind classes on JSX, with nothing pure to
 * import.
 */
describe("the rail gutters its contents, and gutters them the same everywhere", () => {
  it("expanded, bands share a horizontal gutter while the scroller clears the edge fades", () => {
    // Every line starts on the tree's 1rem inset; the footer's account row bleeds its own padding past it.
    expect(fleetTree).toContain('"w-full overflow-x-hidden overflow-y-auto p-4 pr-[calc(1rem-6px)] [scrollbar-gutter:stable]"');
    expect(sidebar).toContain('collapsed ? "px-2 [@media(pointer:coarse)]:px-0.5" : "px-4"');
    expect(sidebar).toContain('collapsed ? "p-2 [@media(pointer:coarse)]:px-0.5" : "px-1.5 py-3"');
  });

  it("collapsed, every band stays px-2 — 8 + a 32px icon + 8 IS the 48px rail", () => {
    // A wider gutter here does not look roomier, it pushes the icons off
    // centre, so the collapsed state is deliberately excluded from all of it.
    // Asserted as the two class strings rather than one concatenated
    // expression: the formatter is free to wrap the ternary across lines, and
    // the contract is what each state renders, not where the line breaks.
    expect(fleetTree).toContain('"w-full overflow-hidden px-2 pt-1 [@media(pointer:coarse)]:px-0.5"');
  });
});

describe("roomier vertical spacing preserves compact horizontal controls", () => {
  // Every element that separates two ROWS, named individually rather than
  // counted — symmetry is the entire request, so one survivor at the old 2px
  // is the defect, and a count would be satisfied by any four of the five.
  it.each([
    ["the list itself", "relative flex flex-1 flex-col gap-3 transition-[padding]"],
    ["the collapse-fade group", "flex shrink-0 flex-col gap-3 transition-opacity"],
    ["the search and filter row", 'className="flex items-center gap-1.5"'],
    ["the loading skeleton, which is shaped like the rows", 'className="flex flex-col gap-3"'],
  ])("gives %s its specified spacing", (_name, className) => {
    expect(fleetTree).toContain(className);
  });

  it("lists the shell's destinations under New workspace, on the rows' own rhythm", () => {
    expect(fleetTree).toMatch(/<div className=\{cn\("flex flex-col gap-0\.5", !collapsed && "-mx-2\.5"\)\}>\s*<div className="flex items-center gap-1\.5">/);
    // A hairline sets Filter apart from New workspace on the one line they share.
    expect(fleetTree).toContain('<Separator orientation="vertical" className="data-[orientation=vertical]:h-4" />');
    expect(fleetTree).toContain("{nav}");
    // One rule closes the destinations, above the first group (pinned when there is one).
    expect(fleetTree).toMatch(/\{nav\}\s*<\/div>\s*\{\/\*[^*]*\*\/\}\s*\{collapsed \? null : <Separator data-testid="rail-nav-divider" \/>\}/);
    // Search leads them: an action in the same row geometry as the routes.
    const nav = sidebar.slice(sidebar.indexOf("nav={"), sidebar.indexOf("/>\n      </div>", sidebar.indexOf("nav={")));
    expect(nav.indexOf("<SearchRow")).toBeGreaterThan(-1);
    expect(nav.indexOf("<SearchRow")).toBeLessThan(nav.indexOf("RAIL_ITEMS.map"));
    expect(sidebar.match(/className=\{navRowClass\(collapsed\)\}/g)).toHaveLength(2);
  });

  it("keeps rows of one group closer than neighboring groups", () => {
    expect(fleetTree).toContain('className="-mx-2.5 flex flex-col gap-0.5 [section+&]:mt-1"');
    expect(fleetTree).toContain('cn("flex flex-col gap-0.5", (isPinned || group.repoName)');
    expect(fleetTree).toContain('className="flex flex-col gap-3"');
  });
});

describe("the daemon's version and uptime live in the status footer, not the rail", () => {
  // They MOVED (#814); they are not duplicated. Two copies of one fact on one
  // screen is how the two come to disagree, so the rail must not render the
  // service strip at all and the footer must be the one that does.
  it("does not mount DaemonStatus in the rail footer", () => {
    // The IMPORT, not the word: a token census cannot tell a mention in prose
    // from a real mount, and asserting the bare name survived a mutation that
    // re-added the component. See `sidebar-footer.test.tsx`.
    expect(sidebar).not.toMatch(/import\s*{[^}]*DaemonStatus[^}]*}\s*from/);
    expect(sidebar).not.toMatch(/<DaemonStatus/);
  });

  it("keeps the rail footer's own destinations and account control", () => {
    // The move is scoped to the service facts — navigation and identity stay.
    expect(sidebar).toContain("RAIL_ITEMS");
    expect(sidebar).toContain("AccountMenu");
  });

  it("replaces the constant status footer with attention nav badges in the rail", () => {
    expect(shell).not.toContain("<StatusFooter");
    expect(shell).toContain("fleetAttention={footer.attention}");
    expect(shell).toContain("usageAttention={footer.usageAttention}");
  });
});

/** Three adjacent 32px bands read through their closing rules, not gaps. */
describe("workspace chrome has a fixed three-band budget", () => {
  it("closes the shell header at the shell band's edge", () => {
    expect(header).toContain('workspace-header');
    expect(css).toMatch(/\.workspace-header\s*\{\s*min-height: var\(--shell-band\)/);
    expect(header).toContain('border-b border-border');
    expect(header).not.toContain('h-8');
  });

  /**
   * `size` PICKS THE TYPE and the explicit height picks the band — the vendored
   * variant welds them, and the caller has always overridden the height. `sm`
   * therefore bought only the smaller type, which measured 9.6px on the built
   * app: metadata size on the app's primary navigation.
   */
  it("uses the vendor's nav type inside the same shell band as the header", () => {
    expect(workPanel).toContain('AdaptiveTabsList');
    expect(workPanel).toContain('workspace-work-tabs');
    expect(css).toMatch(/\.workspace-work-tabs\s*\{\s*min-height: var\(--shell-band\)/);
    expect(workPanel).not.toContain('"pt-4"');
    expect(workPanel).not.toContain('activeTab === "diagram" ? "pt-0" : "pt-4"');
  });

  it("shows or hides the work panel with one toggle, and keeps the work tabs on the vendored line tabs", () => {
    const workspace = readFileSync("components/grove/workspace/index.tsx", "utf8");
    const adaptive = readFileSync("components/grove/workspace/adaptive-tabs.tsx", "utf8");
    const toggle = code("components/grove/shell/pane-toggle.tsx");
    const inbox = code("components/grove/inbox/inbox-page.tsx");
    expect(toggle).toContain("<PanelRightIcon");
    for (const route of [workspace, inbox]) {
      expect(route).toContain("<ShellPaneToggle");
      expect(route).toContain("<PaneToggleSlot");
      expect(route).not.toContain("<PanelRightIcon");
    }
    expect(workspace).not.toContain("AdaptiveTabsList");
    expect(adaptive).toContain('variant="line"');
    expect(adaptive).toContain('@/components/ui/tabs');
    expect(workspace).not.toContain('@/components/assistant-ui/tabs');
    expect(workspace).not.toContain('mt-[8px]');
  });

  /**
   * THE HIT AREA IS PINNED IN GEOMETRY, THE TYPE IS LEFT TO THE RAMP.
   *
   * Every one of these bands carried a `max(12px, …)` inline floor, and
   * measured on the built app that floor was the defect rather than the
   * safeguard: the chrome held 12px while the content it frames rendered
   * 9.6-11.2px, so the frame outweighed the picture on every surface at once.
   * `min-h-[24px]` above is what keeps the pointer and finger targets, which is
   * a separate decision from how large the label reads (design-system §1).
   */
  it("sizes all three bands from the rem ramp, never a fixed pixel floor", () => {
    const workspace = readFileSync("components/grove/workspace/index.tsx", "utf8");
    const sources = {
      header: code("components/grove/shell/shell-header.tsx"),
      workPanel: code("components/grove/workspace/work-panel.tsx"),
      workspace: code("components/grove/workspace/index.tsx"),
    };
    for (const [name, source] of Object.entries(sources)) {
      expect(source, name).not.toContain("max(12px");
      expect(source, name).not.toMatch(/fontSize:/);
    }
  });
});


/**
 * THE SHELL'S LANGUAGE (design-system section 13): one canvas, panels floating
 * on it, one gap. The look lives in `globals.css` as five classes over four
 * tokens, and shell files only NAME those classes. A source census, because the
 * failure is a file quietly drawing its own frame, which renders fine.
 */
describe("the shell is one canvas with floating panels", () => {
  const SHELL_FILES = [
    "components/grove/shell/app-shell.tsx",
    "components/grove/shell/app-sidebar.tsx",
    "components/grove/shell/shell-header.tsx",
    "components/grove/shell/pane-toggle.tsx",
    "components/grove/inbox/inbox-page.tsx",
    "components/grove/annotation/annotation-host.tsx",
    "components/grove/split-handle.tsx",
    "components/grove/workspace/index.tsx",
    "components/grove/public/public-workspace.tsx",
  ];
  const sources = new Map(SHELL_FILES.map((file) => [file, code(file)]));

  it("defines each shell token once, in the theme", () => {
    for (const token of ["--shell-gap", "--shell-band", "--shell-radius", "--shell-hairline"]) {
      expect(css, token).toMatch(new RegExp(`:root \\{[^}]*${token}: [\\d.]+px;`));
    }
    // Every line the shell draws is the one hairline in the one colour.
    expect(css).toMatch(/\.shell-panel:not\(:has\(\.shell-panel\)\) \{[^}]*border: var\(--shell-edge\) solid var\(--shell-line\)/);
    expect(css).toMatch(/\.workspace-work-tabs \{[^}]*border-bottom: var\(--shell-hairline\) solid var\(--shell-line\)/);
    // No second spelling of the gap or the band anywhere in the stylesheet.
    expect(css).not.toMatch(/min-height: (60|52|48|47|45)px/);
  });

  it("draws the rail on the canvas, with no fill or divider of its own", () => {
    expect(shell).toContain("shell-canvas flex h-dvh w-full flex-col overflow-hidden");
    expect(shell).not.toContain("bg-surface-rail");
    expect(shell).not.toContain("border-r");
  });

  it("gives every page one panel, from the one host every route renders in", () => {
    const host = sources.get("components/grove/annotation/annotation-host.tsx")!;
    expect(host.match(/shell-panel/g)).toHaveLength(2);
    expect(shell).toContain("<AnnotationHost>{children}</AnnotationHost>");
    // The workspace splits into two panels of its own.
    expect(sources.get("components/grove/workspace/index.tsx")!.match(/"shell-panel /g)).toHaveLength(2);
  });

  it("never lets a shell file paint its own surface or frame", () => {
    for (const [file, source] of sources) {
      expect(source, file).not.toMatch(/\bbg-(?:surface-(?:base|rail|sunken)|background)\b/);
      expect(source, file).not.toMatch(/\bborder-[lr]\b/);
    }
  });

  it("opens and closes in one layout change, never by tweening a size", () => {
    // Tweening a width re-wraps the transcript on every frame. The slide is
    // `shellTransition`'s view transition; a size transition here undoes it.
    for (const [file, source] of sources) {
      expect(source, file).not.toMatch(/transition-\[(?:width|flex-grow|padding)/);
    }
    expect(css).not.toMatch(/\.shell-(?:stage|split|rail-toggle)[^{]*\{[^}]*transition: (?:width|padding|left)/);
    // With no document (this runner), the change simply runs, exactly once.
    let runs = 0;
    shellTransition(() => { runs += 1; });
    expect(runs).toBe(1);
  });

  it("splits with the shell's gap, through the one handle", () => {
    // ONE handle for every split in the app: the workspace's and the
    // annotation pane's both compose `SplitHandle`. A second `ResizableHandle`
    // call site is how two splits come to draw two different gaps.
    expect(sources.get("components/grove/split-handle.tsx")).toContain('"shell-split h-full after:w-3"');
    expect(css).toMatch(/\.shell-split\s*\{\s*width: var\(--shell-gap\)/);
    for (const file of ["components/grove/workspace/index.tsx", "components/grove/inbox/inbox-page.tsx", "components/grove/annotation/annotation-host.tsx"]) {
      expect(sources.get(file), file).toContain("<SplitHandle");
      expect(sources.get(file), file).not.toContain("<ResizableHandle");
    }
  });
});

/**
 * THE HEADER REPORTS NOTHING ANY MORE — an ABSENCE, so it is pinned as a source
 * census: there is no runtime artifact to assert against once a component is
 * gone, and a deleted file plus a surviving import is exactly the shape that
 * would still typecheck against a stale build.
 *
 * The pill was a scrolling sentence of the agent's own prose, sitting one gap
 * from the pane tabs in a 32px band whose job is to stay still. The claim did
 * not disappear with it: the same `PhaseView` note renders on the Task card,
 * where a reader who came to read a status can read one that is not moving.
 */
describe("the workspace header navigates and no longer reports", () => {
  it("mounts no status pill and keeps no space for one", () => {
    const workspace = readFileSync("components/grove/workspace/index.tsx", "utf8");
    expect(existsSync("components/grove/workspace/status-pill.tsx")).toBe(false);
    expect(workspace).not.toContain("StatusPill");
    expect(workspace).not.toContain("status-pill");
    expect(workspace).not.toContain("agentStatusProps");
    // No reserved column, spacer or replacement mark stood in for it.
    expect(workspace).not.toContain('data-slot="agent-status"');
  });

  it("leaves the sidebar's looping text and the progress APIs alone", () => {
    const overflow = readFileSync("components/grove/overflow-text.tsx", "utf8");
    expect(overflow).toContain("LoopingText");
    expect(overflow).toContain("useOverflowMotion");
    // The adapter the pill consumed is still the fleet's, and still exported.
    expect(readFileSync("lib/grove/adapters/status.ts", "utf8")).toContain(
      "export function agentStatusProps",
    );
  });
});

/** Browser tests measure height and adjacency; these pin the composition boundary. */
describe("session navigation is a flat list, not a stack of cards", () => {
  it("composes neither Grove's card nor the vendored one", () => {
    expect(fleetTree).not.toContain('from "@/components/grove/card"');
    expect(fleetTree).not.toContain('from "@/components/ui/card"');
    expect(fleetTree).not.toContain('h-17 w-full');
  });

  it("gives the link to the title alone", () => {
    const row = code("components/grove/fleet/fleet-tree.tsx").split("function WorkspaceRow")[1];
    const link = row.match(/<Link\b[\s\S]*?<\/Link>/)?.[0];
    expect(link).toBeDefined();
    expect(link).toContain("<LoopingText");
    expect(link).toContain("text-sm");
    expect(link).not.toContain("<AgentMark");
    expect(row).not.toContain('data-testid="rail-context"');
  });

  it("uses the same one-line anatomy for the loading skeleton", () => {
    const skeleton = fleetTree.split("function FleetSkeleton")[1];
    expect(skeleton).not.toContain("<CardShell");
    expect(skeleton).toContain("min-h-8");
  });

  it("keeps options outside the navigation link with an actual pointer floor", () => {
    const row = code("components/grove/fleet/fleet-tree.tsx").split("function WorkspaceRow")[1];
    expect(row.indexOf("</Link>")).toBeLessThan(row.indexOf("<DropdownMenuTrigger"));
    expect(fleetTree).toContain("min-h-[28px] min-w-[28px]");
    expect(row).toContain("TRAILING_TARGET");
    expect(row).not.toContain("opacity-80");
  });
});

describe("the sidebar keeps its scanned-text and project identity contracts", () => {
  it("does not compose the mono branch label, and no rail file asks for font-mono", () => {
    const metrics = readFileSync("components/grove/fleet/workspace-metrics.tsx", "utf8");
    for (const source of [fleetTree, sidebar, metrics]) {
      expect(source).not.toContain("font-mono");
    }
    expect(fleetTree).not.toContain("BranchLabel");
    // The rail row is two lines: the branch lives in the overview and on Info.
    expect(fleetTree).not.toContain("BRANCH_GLYPH");
  });

  it("keeps a flat row's project name in the accessible name rather than a second line", () => {
    expect(fleetTree).toContain("${row.repoName}. ${state.agent_name}.`}");
    expect(fleetTree).not.toContain("PROJECT_MIN_WIDTH");
  });

  it("the fleet card still applies the project floor — this was a RAIL change only", () => {
    const card = readFileSync("components/grove/fleet/workspace-card.tsx", "utf8");
    expect(card).toMatch(/<ProjectLabel\s+name=\{repoName\}\s+className=\{PROJECT_MIN_WIDTH\}\s*\/>/);
    expect(card).not.toMatch(/<BranchLabel name=\{state\.branch\} className=/);
  });
});
