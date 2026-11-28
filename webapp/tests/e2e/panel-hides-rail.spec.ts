import { expect, test, type Page } from "@playwright/test";
import { FIXTURE_WORKSPACES } from "./_fixtures";

const workWidth = (page: Page) =>
  page.evaluate(() => {
    const panels = [...document.querySelectorAll<HTMLElement>("[data-testid='workspace-page'] [data-panel]")];
    return panels.length === 2 ? panels[1].getBoundingClientRect().width : -1;
  });

test("opening the work panel hides the rail; closing leaves it", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("grove.onboarding.seen", "true"));
  await page.goto(`/w/${FIXTURE_WORKSPACES[0].id}`);
  const rail = page.getByTestId("app-sidebar"); const pane = page.getByTestId("pane-toggle");
  await expect(pane).toBeVisible();
  if ((await pane.getAttribute("aria-pressed")) === "true") await pane.click();
  if ((await rail.getAttribute("data-collapsed")) === "true") await page.getByTestId("shell-sidebar-toggle").click();
  await expect(rail).toHaveAttribute("data-collapsed", "false");
  await pane.click();
  await expect(rail).toHaveAttribute("data-collapsed", "true");
  await expect(pane).toHaveAttribute("aria-pressed", "true");
  await pane.click();
  await expect(rail).toHaveAttribute("data-collapsed", "true");
});

// A panel the toggle says is hidden must be hidden after a reload too: shown
// there, it had no divider and could not be clicked.
test("the work panel's width always agrees with its toggle", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("grove.onboarding.seen", "true"));
  await page.goto(`/w/${FIXTURE_WORKSPACES[0].id}`);
  const pane = page.getByTestId("pane-toggle");
  await expect(pane).toBeVisible();
  if ((await pane.getAttribute("aria-pressed")) === "true") await pane.click();
  await expect(pane).toHaveAttribute("aria-pressed", "false");
  for (const pressed of ["false", "true", "false"]) {
    await page.reload();
    await expect(pane).toHaveAttribute("aria-pressed", pressed);
    await page.waitForTimeout(500);
    if (pressed === "true") {
      expect(await workWidth(page)).toBeGreaterThan(200);
      await expect(page.locator('[data-slot="resizable-handle"]')).toBeVisible();
    } else expect(await workWidth(page)).toBe(0);
    await pane.click();
    await page.waitForTimeout(400);
  }
});
