import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { SessionOverview } from "@/components/grove/fleet/session-overview";
import { workspace } from "@/tests/fixtures/fleet";

const tree = readFileSync(
  new URL("../../components/grove/fleet/fleet-tree.tsx", import.meta.url),
  "utf8",
);

const css = readFileSync(
  new URL("../../app/globals.css", import.meta.url),
  "utf8",
);

describe("sidebar overview integration", () => {
  it("does not present HEAD as a base branch or a meaningful divergence", () => {
    const ws = workspace({ id: "root", state: "working" });
    ws.state.base_branch = "HEAD";
    ws.base_ahead = 42;
    ws.base_behind = 17;
    const html = renderToStaticMarkup(
      createElement(SessionOverview, { workspace: ws }),
    );
    expect(html).toContain("No separate base");
    expect(html).not.toContain("<code>HEAD</code>");
    expect(html).not.toContain("42 ahead");
    expect(html).not.toContain("17 behind");
  });
  it("stays a glance: a narrow measure, one type step above the caption", () => {
    const tooltip = css.slice(css.indexOf(".session-overview-tooltip {"));
    expect(tooltip.slice(0, tooltip.indexOf("}"))).toContain("width: min(22rem");
    expect(css).toMatch(/\.session-overview \{ font-size: var\(--text-sm\); line-height: 1\.\d+;/);
    expect(css).toMatch(/\.session-overview-heading \{ font-size: var\(--text-xs\);/);
  });
  it("sits on the theme's own popover surface, never inverted against the page", () => {
    // The inverted panel (white on the dark theme) read as a glare and was
    // removed on request. Nothing may re-declare the theme's tokens in here.
    const start = css.indexOf(".session-overview-tooltip {");
    const rule = css.slice(start, css.indexOf("}", start));
    expect(rule).toContain("--overview-fill: var(--popover);");
    expect(rule).not.toMatch(/--(?:content-primary|foreground|success|warning|destructive|info|primary):/);
    expect(css).not.toContain(".dark .session-overview-tooltip");
  });
  it("puts ONE fact on a row, every label in the same column", () => {
    expect(css).toMatch(/\.session-overview-field \{ display: grid; grid-template-columns: 4\.75rem minmax\(0, 1fr\); column-gap: 0\.75rem;/);
    expect(css).toContain(".session-overview-fields { display: flex; flex-direction: column;");
    expect(css).not.toContain(".session-overview-wide");
    const overview = readFileSync(new URL("../../components/grove/fleet/session-overview.tsx", import.meta.url), "utf8");
    expect(overview).not.toMatch(/\bwide\b/);
  });
  it("replaces the raw row tooltip with the session overview", () => {
    expect(tree).toContain(
      "<SessionOverview workspace={row.workspace} project={row.repoName} unread={unread}",
    );
    const tooltip = tree.slice(
      tree.indexOf('<TooltipContent side="left"'),
      tree.indexOf(
        "</TooltipContent>",
        tree.indexOf('<TooltipContent side="left"'),
      ),
    );
    expect(tooltip).not.toContain("SessionMetricDetails");
    expect(tooltip).not.toContain("Created");
    expect(tooltip).not.toContain("Last update");
    expect(tooltip).not.toContain("state.title");
  });
});
