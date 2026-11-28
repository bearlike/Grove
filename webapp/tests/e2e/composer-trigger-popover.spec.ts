import { expect, test } from "@playwright/test";
import { openSharpSurface } from "./sharp-surface-probe";

// The slash picker is absolutely positioned above the composer. A scroll box
// around the composer clips it to the strip above the bar, so a real command
// list (taller than the fake daemon's one item) vanished under the thread.
test("the slash picker paints above the thread, however tall it grows", async ({ page }) => {
  await openSharpSurface(page, "info", 300, "dark");
  const input = page.getByRole("textbox", { name: "Message input", exact: true });
  await input.click();
  await input.pressSequentially("/");
  const popover = page.locator('[data-slot="composer-trigger-popover"]').first();
  await expect(popover).toBeVisible();
  const report = await popover.evaluate((pop) => {
    // Stand in for a long command list without depending on fixture data.
    (pop as HTMLElement).style.minHeight = "400px";
    const r = pop.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 8);
    return { inside: !!hit && pop.contains(hit), hit: hit ? `${hit.tagName} ${hit.className.toString().slice(0, 80)}` : null };
  });
  expect(report.inside, `covered by ${report.hit}`).toBe(true);
});
