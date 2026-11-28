import { expect, test } from "@playwright/test";

// Closed → peek on hover → closed again once the pointer leaves the toggle and the rail.
test("the peeking rail closes when the pointer leaves it", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("grove.onboarding.seen", "true");
    localStorage.setItem("grove.sidebar.collapsed", "true");
  });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/");
  const rail = page.getByTestId("app-sidebar");
  await expect(rail).toHaveAttribute("data-collapsed", "true");
  await page.getByTestId("shell-sidebar-toggle").hover();
  await expect(rail).toHaveAttribute("data-peek", "true");
  // Straight off the toggle onto the page.
  await page.mouse.move(900, 400, { steps: 5 });
  await expect(rail).toHaveAttribute("data-peek", "false");
  // Through the rail, then out.
  await page.getByTestId("shell-sidebar-toggle").hover();
  await expect(rail).toHaveAttribute("data-peek", "true");
  await page.mouse.move(120, 300, { steps: 5 });
  await page.waitForTimeout(400);
  await expect(rail).toHaveAttribute("data-peek", "true");
  await page.mouse.move(900, 400, { steps: 5 });
  await expect(rail).toHaveAttribute("data-peek", "false");
  // Out across a row's preview card, which opens beside the rail and belongs to it.
  await page.getByTestId("shell-sidebar-toggle").hover();
  await rail.getByTestId("fleet-row").first().hover();
  const card = page.locator(".session-overview-tooltip");
  await expect(card).toBeVisible();
  const box = (await card.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 5 });
  await page.mouse.move(1100, 600, { steps: 5 });
  await expect(rail).toHaveAttribute("data-peek", "false");
});
