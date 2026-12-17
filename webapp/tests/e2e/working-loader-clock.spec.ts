import { expect, test, type Browser, type Page } from "@playwright/test";

import { FIXTURE_ACTIVITY } from "./_fixtures";
import type { DashboardSnapshotView } from "@/lib/grove/api";

/**
 * The working mark is a CSS animation, so what there is to verify is what the
 * browser paints: every mounted mark moves, they all show the same frame, and
 * a reader who asks for less motion still sees it move.
 *
 * A `node` render cannot see any of this, which is why it lives here. Counts
 * are read off the page: `/fleet` draws a working workspace twice, once in the
 * rail and once on its card.
 */
const WORKING_ROWS = 3;

/**
 * A fleet whose every row is working, so the rail mounts several marks driven
 * by the one module clock. The template workspace's first session already
 * reports `working`; only identity varies per row.
 */
function workingFleet(): DashboardSnapshotView {
  const template = FIXTURE_ACTIVITY.projects[0].workspaces[0];
  const workspaces = Array.from({ length: WORKING_ROWS }, (_, index) => ({
    ...structuredClone(template),
    state: {
      ...structuredClone(template.state),
      id: `eeeeeeeeeeeeeeeeeeeeeeeeeeeeee${index}`,
      title: `Working row ${index}`,
    },
  }));
  return {
    ...structuredClone(FIXTURE_ACTIVITY),
    projects: [{ ...structuredClone(FIXTURE_ACTIVITY.projects[0]), workspaces }],
    total_workspaces: workspaces.length,
  };
}

/**
 * Serve the synthetic fleet and silence the event stream — the fake daemon
 * pushes its own snapshot on connect and would otherwise overwrite this one
 * after the page had settled.
 */
async function useWorkingFleet(page: Page): Promise<void> {
  await page.route("**/api/grove/activity", (route) => route.fulfill({ json: workingFleet() }));
  await page.route("**/api/grove/events", (route) =>
    route.fulfill({ status: 200, contentType: "text/event-stream", body: "" }),
  );
}

/** One sample of every mounted loader's matrix. */
/** Each mark's sixteen computed opacities, as the browser paints them now. */
async function opacities(page: Page): Promise<readonly string[]> {
  return page.evaluate(() =>
    [...document.querySelectorAll('[data-testid="working-mark"]')].map((mark) =>
      [...mark.querySelectorAll(".working-matrix > span")]
        .map((cell) => Number(getComputedStyle(cell).opacity).toFixed(1))
        .join(","),
    ),
  );
}

async function samples(page: Page, count = 8): Promise<readonly (readonly string[])[]> {
  const seen: (readonly string[])[] = [];
  for (let index = 0; index < count; index += 1) {
    seen.push(await opacities(page));
    await page.waitForTimeout(170);
  }
  return seen;
}

test("every mounted mark is a moving 4x4 matrix, and they all show the same frame", async ({ page }) => {
  await useWorkingFleet(page);
  await page.goto("/fleet");
  await expect(page.getByTestId("working-mark").first()).toBeVisible();
  const mounted = await page.getByTestId("working-mark").count();
  expect(mounted).toBeGreaterThan(1);
  await expect(page.getByTestId("working-mark").first().locator(".working-matrix > span")).toHaveCount(16);

  const seen = await samples(page);
  expect(new Set(seen.map((marks) => marks[0])).size).toBeGreaterThan(1);
  // `inPhase` starts every animation at time zero, on mount and on each restart, so the marks line up.
  for (const marks of seen) {
    expect(marks).toHaveLength(mounted);
    expect(new Set(marks).size).toBe(1);
  }
});

test.describe("reduced motion", () => {
  /** Opened explicitly: the project's fixture type does not carry `reducedMotion`. */
  async function reducedMotionPage(browser: Browser): Promise<Page> {
    const context = await browser.newContext({ reducedMotion: "reduce" });
    const page = await context.newPage();
    await useWorkingFleet(page);
    await page.goto("/fleet");
    await expect(page.getByTestId("working-mark").first()).toBeVisible();
    return page;
  }

  test("the matrix still pulses", async ({ browser }) => {
    const page = await reducedMotionPage(browser);
    try {
      const seen = await samples(page);
      expect(new Set(seen.map((marks) => marks[0])).size).toBeGreaterThan(1);
      const cell = page.getByTestId("working-mark").first().locator(".working-matrix > span").first();
      expect(await cell.evaluate((node) => getComputedStyle(node).animationName)).toBe("working-wave");
    } finally {
      await page.context().close();
    }
  });

  test("the working label shimmers, and the rail's mark has no label to shimmer", async ({ browser }) => {
    const page = await reducedMotionPage(browser);
    try {
      await expect(page.getByTestId("working-mark").first().locator(".shimmer")).toHaveCount(0);

      // The fixture's own workspace: the fake daemon reports it working, and
      // its stream replaces a synthetic snapshot a moment after load.
      await page.goto(`/w/${FIXTURE_ACTIVITY.projects[0].workspaces[0].state.id}`);
      const label = page.getByTestId("working-loader").locator(".shimmer");
      await expect(label).toHaveText("Working");
      const animation = await label.evaluate((node) => {
        const style = getComputedStyle(node);
        return { name: style.animationName, duration: style.animationDuration, iterations: style.animationIterationCount };
      });
      expect(animation.name).toBe("tw-shimmer");
      expect(animation.duration).not.toBe("0s");
      expect(animation.iterations).toBe("infinite");
    } finally {
      await page.context().close();
    }
  });
});
