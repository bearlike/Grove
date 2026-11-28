import { expect, test, type Locator, type Page } from "@playwright/test";
import { SHARP_SURFACE_WORKSPACE_ID } from "./sharp-surface-probe";

/**
 * The model list's stat badges and its sort/badge menu, driven in a real browser.
 *
 * Geometry is asserted rather than eyeballed: the selection check is absolutely
 * placed by the vendored row, so a badge colliding with it renders without any
 * error and only a measured box catches it.
 */

const IDS = [
  "anthropic-opus",
  "anthropic-gpt-6-astra",
  "anthropic-gemini-4-neon",
  "anthropic-haiku",
  "anthropic-mystery",
];
const CATALOG = [
  { id: "anthropic-opus", name: null, context_window: null, score: 51.8, output_cost: 20, speed: 82 },
  { id: "anthropic-gpt-6-astra", name: null, context_window: null, score: 54.9, output_cost: 50, speed: 60 },
  { id: "anthropic-gemini-4-neon", name: null, context_window: null, score: 59.8, output_cost: 15, speed: 120 },
  { id: "anthropic-haiku", name: null, context_window: null, score: 30, output_cost: 0.5 },
  { id: "anthropic-mystery", name: null, context_window: null },
];

async function openModelList(page: Page): Promise<Locator> {
  await page.route("**/api/grove/workspaces/*/controls", (route) =>
    route.fulfill({
      json: {
        current_model: "anthropic-opus",
        models: IDS,
        commands: [],
        skills: [],
        mcp_servers: [],
        permission_mode: "default",
      },
    }),
  );
  await page.route("**/api/grove/models?*", (route) => route.fulfill({ json: CATALOG }));
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto(`/w/${SHARP_SURFACE_WORKSPACE_ID}`);
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await page.getByTestId("composer-model-trigger").click();
  await page.getByTestId("composer-more-models").click();
  const list = page.getByTestId("composer-model-list");
  await expect(list).toBeVisible();
  return list;
}

const names = (list: Locator) =>
  list.getByTestId("composer-model-item").evaluateAll((items) =>
    items.map((item) => item.querySelector(".truncate")?.textContent ?? ""),
  );

test("badges sit in columns clear of the selection check, under a visible search rule", async ({ page }) => {
  const list = await openModelList(page);

  const search = list.getByTestId("model-picker-search");
  await expect(search).toHaveCSS("border-bottom-width", "1px");
  await expect(search).toHaveCSS("border-bottom-style", "solid");
  const ruleColour = await search.evaluate((el) => getComputedStyle(el).borderBottomColor);
  expect(ruleColour).not.toMatch(/rgba\(.*,\s*0\)|transparent/);

  const opus = list.getByTestId("composer-model-item").filter({ hasText: "opus" });
  await expect(opus).toHaveAttribute("aria-selected", "true");
  await expect(opus.getByTestId("model-stat")).toHaveCount(3);
  await expect(list.getByTestId("composer-model-item").filter({ hasText: "mystery" }).getByTestId("model-stats")).toHaveCount(0);

  // The check is the row's last absolutely placed child; the last badge must end before it.
  const lastBadge = await opus.getByTestId("model-stat").last().boundingBox();
  const check = await opus.locator("span.absolute").last().boundingBox();
  expect(lastBadge && check && lastBadge.x + lastBadge.width).toBeLessThanOrEqual(check!.x);

  // Each kind is one column: the speed badge and haiku's empty speed slot share an edge.
  const xs = await list.locator('[data-kind="speed"]').evaluateAll((els) =>
    els.map((el) => Math.round(el.getBoundingClientRect().left)),
  );
  expect(new Set(xs).size).toBe(1);
  await page.screenshot({ path: "test-results/model-picker-stats.png" });
});

/** Open one of the menu's two submenus and choose a radio item in it; the menu stays open. */
async function choose(page: Page, submenu: "Sort by" | "Order", item: string): Promise<void> {
  await page.getByRole("menuitem", { name: new RegExp(`^${submenu}`) }).hover();
  await page.getByRole("menuitemradio", { name: item, exact: true }).click();
}

test("property, direction and badges are set in one visit to the menu, and remembered", async ({ page }) => {
  let list = await openModelList(page);

  await list.getByTestId("model-picker-menu").click();
  const order = page.getByRole("menuitem", { name: /^Order/ });
  // The catalog's own order has no direction, so that choice is parked until a property is picked.
  await expect(order).toHaveAttribute("aria-disabled", "true");

  await choose(page, "Sort by", "Score");
  await expect.poll(() => names(list)).toEqual(["gemini-4-neon", "gpt-6-astra", "Opus", "Haiku", "Mystery"]);
  await expect(order).not.toHaveAttribute("aria-disabled", "true");

  await choose(page, "Order", "Ascending");
  // A row with no score stays last in either direction.
  await expect.poll(() => names(list)).toEqual(["Haiku", "Opus", "gpt-6-astra", "gemini-4-neon", "Mystery"]);

  await page.getByRole("menuitemcheckbox", { name: "Speed" }).click();
  await expect(list.locator('[data-kind="speed"]')).toHaveCount(0);

  await choose(page, "Sort by", "Output cost");
  await expect.poll(() => names(list)).toEqual(["Haiku", "gemini-4-neon", "Opus", "gpt-6-astra", "Mystery"]);
  await page.screenshot({ path: "test-results/model-picker-menu.png" });

  // Nothing above closed the menu; Escape closes it and leaves the model list open.
  await expect(page.getByRole("menuitemcheckbox", { name: "Speed" })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(list).toBeVisible();

  await page.reload();
  list = await openModelList(page);
  expect(await names(list)).toEqual(["Haiku", "gemini-4-neon", "Opus", "gpt-6-astra", "Mystery"]);
  await expect(list.locator('[data-kind="speed"]')).toHaveCount(0);
});

test("a provider sort heads each vendor's group alphabetically, in the chosen direction", async ({ page }) => {
  const list = await openModelList(page);
  const headings = () => list.locator("[cmdk-group-heading]").allTextContents();
  await list.getByTestId("model-picker-menu").click();
  await choose(page, "Sort by", "Provider");
  await expect.poll(headings).toEqual(["OpenAI", "Google", "Anthropic", "Other"]);
  await choose(page, "Order", "Ascending");
  await expect.poll(headings).toEqual(["Anthropic", "Google", "OpenAI", "Other"]);
});
