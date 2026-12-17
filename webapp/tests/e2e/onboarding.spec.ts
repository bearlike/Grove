import { expect, test, type Locator, type Page } from "@playwright/test";

import { DEMO_INBOX_THREAD_ID, DEMO_WORKSPACE_ID } from "../../components/grove/onboarding/demo-workspace";
import { ONBOARDING_STEPS, SAMPLE_IMAGE_URL } from "../../components/grove/onboarding/steps";

/**
 * The tour is a browser-only artifact: a mask cut over a live rectangle and a
 * popover positioned against it, both measured off the real layout. The unit
 * census proves every selector names something; this proves the something is
 * on screen at the moment the step reaches it — including anchors that only
 * exist because a demand ran (a staged chip, the annotation pane, a work tab
 * on a route the tour navigated to) — and that the hole is cut where the
 * anchor actually is, which is the bug the 2026-09-14 screenshots showed.
 */

/** Mark the tour as seen before the app boots, so the auto-open cannot race a test. */
async function seen(page: Page): Promise<void> {
  await page.addInitScript(() => window.localStorage.setItem("grove.onboarding.seen", "true"));
}

/** Click "Take the tour" from the account menu until the card appears: a click before hydration is silently dropped. */
async function openTour(page: Page): Promise<void> {
  await expect(page.locator('[data-pill="project"]')).toBeEnabled({ timeout: 60_000 });
  await expect(async () => {
    await page.getByTestId("account-menu").click();
    await page.getByTestId("account-take-tour").click();
    await expect(page.getByTestId("onboarding-card")).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
}

/** The mask's cut-out must sit on the anchor: reactour draws it as the 2nd `rect` of the mask. */
async function expectHoleOver(page: Page, anchor: Locator): Promise<void> {
  // reactour draws the hole as the LAST rect in the mask (the transparent
  // click-through highlight), sized as inline style — so a rect inside the
  // SVG `<mask>` has no layout box, and the rendered one is what is compared.
  const hole = page.locator(".reactour__mask rect").last();
  const pad = 6; // the mask padding the tour asks for
  await expect
    .poll(async () => {
      const rect = await hole.boundingBox();
      const target = await anchor.boundingBox();
      if (!rect || !target) return "missing";
      // The padded hole is clipped by the viewport for an anchor flush with
      // an edge (the rail), so compare the padded anchor clamped the same way.
      const want = { x: Math.max(0, target.x - pad), y: Math.max(0, target.y - pad) };
      const dx = rect.x - want.x;
      const dy = rect.y - want.y;
      const dw = rect.width - 2 * pad - target.width;
      return Math.abs(dx) < 4 && Math.abs(dy) < 4 && Math.abs(dw) < 4
        ? "ok"
        : `hole ${JSON.stringify(rect)} vs anchor ${JSON.stringify(target)}`;
    }, { message: "mask hole tracks the anchor", timeout: 5_000 })
    .toBe("ok");
  // The highlight rect carries the glow ring, and it is the rendered element.
  await expect(hole).toHaveClass(/tour-highlight/);
  const stroke = await hole.evaluate((el) => getComputedStyle(el).strokeWidth);
  expect(parseFloat(stroke)).toBeGreaterThan(0);
  // And the popover is inside the viewport.
  const card = await page.getByTestId("onboarding-card").boundingBox();
  const viewport = page.viewportSize()!;
  expect(card!.x).toBeGreaterThanOrEqual(0);
  expect(card!.y).toBeGreaterThanOrEqual(0);
  expect(card!.x + card!.width).toBeLessThanOrEqual(viewport.width);
  expect(card!.y + card!.height).toBeLessThanOrEqual(viewport.height);
}

const STEPS = ONBOARDING_STEPS;

test.describe("onboarding tour", () => {
  test("opens once on a first visit, and never again", async ({ page }) => {
    await page.goto("/");
    const card = page.getByTestId("onboarding-card");
    await expect(card).toBeVisible({ timeout: 60_000 });
    await expect(card).toHaveAttribute("data-step", "0");
    await page.getByTestId("onboarding-close").click();
    await expect(card).toBeHidden();

    await page.reload();
    await expect(page.getByTestId("launch-page")).toBeVisible({ timeout: 60_000 });
    await page.waitForTimeout(1_200);
    await expect(card).toBeHidden();
  });

  test("walks the full tour across the four routes with the hole on the anchor", async ({ page }) => {
    await seen(page);
    // The demo workspace's Diagram tab embeds the hosted draw.io editor; the
    // tour only needs the TAB, so the editor is stubbed the way diagram.spec
    // does rather than reaching the network.
    await page.route("https://embed.diagrams.net/**", (route) =>
      route.fulfill({ status: 200, contentType: "text/html", body: "<!doctype html><title>stub</title>" }),
    );
    await page.goto("/");
    await openTour(page);

    const card = page.getByTestId("onboarding-card");
    for (const [index, step] of STEPS.slice(0, -1).entries()) {
      await expect(card).toHaveAttribute("data-step", String(index), { timeout: 15_000 });
      await expect(card.getByRole("heading", { name: step.title })).toBeVisible();
      const preview = card.locator("img.tour-preview");
      const dark = await page.locator("html").evaluate((el) => el.classList.contains("dark"));
      await expect(preview).toHaveAttribute("src", `/onboarding/previews/${step.scene}-${dark ? "light" : "dark"}.webp`);
      await expect(preview).toBeVisible();
      await expect(preview).toHaveJSProperty("naturalWidth", 672);
      await expect(card).toBeInViewport({ ratio: 1 });
      const anchor = page.locator(step.selector).first();
      await expect(anchor, `${step.title} anchor`).toBeVisible({ timeout: 15_000 });
      // A stop with its own padding or a union hole is not the padded anchor.
      if (step.position !== "center" && !step.highlight && !step.padding) await expectHoleOver(page, anchor);
      // A stop about a menu shows the menu, open.
      if (step.open) await expect(page.locator(step.open).first()).toHaveAttribute("aria-expanded", "true");
      // The transcript step must show the SAMPLE'S turns, promptly: the demo
      // is written into the activity cache on open, so the page resolves a
      // session immediately instead of waiting for a stream reconnect.
      if (step.title === "Transcript and steering") {
        await expect(page.getByTestId("transcript").first()).toContainText("Add a health endpoint", { timeout: 5_000 });
        await expect(page.getByText("Pick a session to follow")).toHaveCount(0);
        await expect(page).toHaveURL(new RegExp(`/w/${DEMO_WORKSPACE_ID}`));
        await expect(page.getByTestId("shell-header")).toContainText("Sample ·");
        await expect(page.getByTestId("queue-pill")).toBeVisible();
      }
      if (step.title === "Draw with the agent") {
        await expect(page.getByTestId("work-panel-tab-diagram")).toHaveAttribute("data-state", "active");
      }
      if (step.title === "Agent mail, on your schedule") {
        await expect(page).toHaveURL(new RegExp(`/inbox\\?c=${DEMO_INBOX_THREAD_ID}`));
        await expect(page.getByTestId("mail-row").first()).toContainText("Sample · Health endpoint");
      }
      if (step.title === "Decisions and files in one thread") {
        await expect(page.getByTestId("mail-question-group")).toContainText("GET /healthz");
        await expect(page.getByTestId("mail-attachment-footer")).toContainText("plan.md");
      }
      // The board stop is samples only, and its cards change column by themselves.
      if (step.title === "The board") {
        const cards = page.getByTestId("fleet-board-card");
        await expect(cards).toHaveCount(7);
        const counts = (): Promise<string> =>
          page.getByTestId("fleet-board-column").evaluateAll((columns) => columns.map((column) => column.getAttribute("data-count")).join(","));
        const before = await counts();
        await expect.poll(counts, { timeout: 6_000 }).not.toBe(before);
      }
      if (step.title === "Task, tickets and artifacts") {
        await expect(page.getByTestId("artifact-refs")).toContainText("Implementation plan");
        await expect(page.getByTestId("ticket-refs")).toContainText("412");
        await expect(page.getByTestId("ticket-refs")).toContainText("418");
        await expect(page.getByTestId("task-phase-summary")).toBeVisible();
      }
      await page.getByTestId("onboarding-next").click();
    }
    await expect(card.getByRole("heading", { name: "You’re all set!" })).toBeVisible();
    await expect(card).toContainText("Thanks for trying Grove");
    await expect(card).toContainText(`${STEPS.length} of ${STEPS.length}`);
    await expect(card).toBeInViewport({ ratio: 1 });
    const issues = card.getByRole("link", { name: "Grove Issues on GitHub" });
    await expect(issues).toHaveAttribute("href", "https://github.com/bearlike/Grove/issues");
    await expect(issues).toHaveAttribute("target", "_blank");
    await page.getByTestId("onboarding-back").click();
    await expect(card.getByRole("heading", { name: "The board" })).toBeVisible();
    await page.getByTestId("onboarding-next").click();
    await expect(page.getByTestId("onboarding-next")).toHaveText("Finish");
    await expect(page.getByTestId("onboarding-next").locator("kbd")).toHaveCount(0);
    // The demo is torn down with the tour: the route leaves it and nothing invented stays.
    await page.getByTestId("onboarding-next").click();
    await expect(card).toBeHidden();
    await expect(page).toHaveURL(/\/$/);

    // The landing brief the tour wrote was cleared by `reset`; the staged
    // sample image stays, and the demo project is gone from the rail.
    await expect(page.getByTestId("launch-input")).toHaveValue("", { timeout: 60_000 });
    await expect(page.getByTestId("launch-attachments")).toContainText("tour-sample-annotated-photo.webp");
    await expect(page.getByTestId("fleet-tree")).not.toContainText("Sample · Health endpoint", { timeout: 15_000 });
  });

  test("keeps the preview opposite the app when the system theme changes", async ({ page }) => {
    await seen(page);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/");
    await openTour(page);
    const preview = page.getByTestId("onboarding-card").locator("img.tour-preview");
    await expect(preview).toHaveAttribute("src", /welcome-light\.webp$/);
    await page.emulateMedia({ colorScheme: "light" });
    await expect(preview).toHaveAttribute("src", /welcome-dark\.webp$/);
  });

  test("re-measures when a demand changes the layout, without a tab switch", async ({ page }) => {
    await seen(page);
    await page.goto("/");
    await openTour(page);
    const card = page.getByTestId("onboarding-card");
    // Hold the sample back. The card must never disappear, even for a frame,
    // while the highlight moves from the composer to the new editor.
    let release!: () => void;
    const staged = new Promise<void>((resolve) => { release = resolve; });
    await page.route(SAMPLE_IMAGE_URL, async (route) => {
      await staged;
      await route.continue();
    });
    for (let i = 0; i < 4; i += 1) await page.getByTestId("onboarding-next").click();
    const original = await card.elementHandle();
    await page.getByTestId("onboarding-next").click();
    await expect(card).toHaveAttribute("data-step", "5");
    await expectHoleOver(page, page.getByTestId("launch-composer"));
    release();
    await expect(page.getByTestId("launch-attachments")).toContainText("tour-sample-annotated-photo.webp", { timeout: 15_000 });
    const pane = page.getByTestId("annotation-pane");
    await expect(pane).toBeVisible({ timeout: 15_000 });
    await expectHoleOver(page, pane);
    expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
    await page.getByTestId("onboarding-back").click();
    await expect(pane).toBeHidden();
    await page.keyboard.press("ArrowRight");
    await expectHoleOver(page, pane);
    await expect(page.getByTestId("launch-attachments").getByRole("group")).toHaveCount(1);
  });

  test("is reachable from the account menu on any page, and lands on the composer", async ({ page }) => {
    await seen(page);
    await page.goto("/fleet");
    await expect(page.getByTestId("fleet-page")).toBeVisible({ timeout: 60_000 });
    // `/fleet` auto-collapses the rail on entry, so wait for that settle and reopen it before opening the account menu.
    await expect(page.locator('[data-testid="app-sidebar"][data-collapsed="true"]')).toBeAttached({ timeout: 10_000 });
    await page.getByTestId("shell-sidebar-toggle").click();
    await expect(page.getByTestId("app-sidebar")).toHaveAttribute("data-collapsed", "false");
    await page.getByTestId("account-menu").click();
    await page.getByTestId("account-take-tour").click();
    await expect(page.getByTestId("launch-page")).toBeVisible({ timeout: 30_000 });
    const card = page.getByTestId("onboarding-card");
    await expect(card).toBeVisible({ timeout: 15_000 });
    await expect(card.getByRole("button", { name: "Skip" }).locator("kbd")).toHaveCount(0);
    await expect(card.getByRole("button", { name: "Continue" }).locator("kbd")).toBeVisible();
    await page.keyboard.press("ArrowRight");
    await expect(card).toHaveAttribute("data-step", "1");
    await expect(card.getByRole("button", { name: "Back" }).locator("kbd")).toBeVisible();
    await page.keyboard.press("ArrowLeft");
    await expect(card).toHaveAttribute("data-step", "0");
    await page.keyboard.press("Escape");
    await expect(card).toBeHidden();
  });
});
