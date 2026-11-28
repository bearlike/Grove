import { expect, test } from "@playwright/test";

// Every expanded-rail line starts on one vertical: the rail toggle's glyph, the project
// picker's edge, each action and nav icon, group chevrons, the block a group's rows
// indent from (it draws no line of its own),
// and ungrouped row marks. The account avatar shares it by construction (footer
// px-1.5 + button px-2.5 = the tree's p-4); the fake daemon serves no identity.
// 260px tall forces the list to scroll: the scrollbar must not widen the right inset.
for (const height of [900, 260]) test(`expanded rail content starts on one vertical line at ${height}px tall`, async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("grove.onboarding.seen", "true"));
  await page.setViewportSize({ width: 1280, height });
  await page.goto("/");
  const rail = page.locator("aside");
  await expect(rail.getByTestId("fleet-project-heading").first()).toBeVisible();

  const edges = await rail.evaluate((aside) => {
    const left = (el: Element | null | undefined): number | null =>
      el ? el.getBoundingClientRect().left - aside.getBoundingClientRect().left : null;
    const heading = aside.querySelector('[data-testid="fleet-project-heading"]');
    return {
      // The toggle frame's outer stroke starts 2/24 into its icon.
      toggle: (() => { const svg = document.querySelector('[data-testid="shell-sidebar-toggle"] svg'); return svg ? left(svg)! + svg.getBoundingClientRect().width * 2 / 24 : null; })(),
      picker: left(aside.querySelector('[data-testid="rail-project-context"]')),
      create: left(aside.querySelector('[data-testid="fleet-create-rail"] svg')),
      search: left(aside.querySelector('[data-testid="sidebar-search-trigger"] svg')),
      divider: left(aside.querySelector('[data-testid="rail-nav-divider"]')),
      heading: left(heading?.querySelector("button")),
      rows: left(heading?.parentElement?.querySelector(".fold > div")),
    };
  });
  for (const [name, x] of Object.entries(edges)) {
    expect(x, name).not.toBeNull();
    expect(x!, name).toBeCloseTo(edges.picker!, 1);
  }
  // No guide line runs down a group: the indent alone carries the grouping.
  await expect(rail.locator('[data-testid="fleet-project-heading"] ~ .fold > div').first()).toHaveCSS("border-left-width", "0px");

  // The trailing column mirrors that inset from the tree's right edge (the rail's border sits outside it).
  const insets = await rail.getByTestId("fleet-tree").evaluate((tree) => {
    const right = tree.getBoundingClientRect().right;
    return [
      '[data-testid="rail-project-context"]',
      '[aria-label^="Filter"] svg',
      '[data-testid="fleet-group-create"] svg',
      '[data-testid="rail-shortcut"]',
    ].map((s) => { const el = tree.querySelector(s); return el ? right - el.getBoundingClientRect().right : null; });
  });
  for (const inset of insets) {
    expect(inset).not.toBeNull();
    expect(Math.abs(inset! - edges.picker!)).toBeLessThan(0.75);
  }
});
