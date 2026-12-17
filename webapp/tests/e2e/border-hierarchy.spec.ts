import { expect, test } from "@playwright/test";

import { FIXTURE_WORKSPACES } from "./_fixtures";

type Rgb = readonly [number, number, number];

function linear(channel: number): number {
  const normalized = channel / 255;
  return normalized <= 0.04045
    ? normalized / 12.92
    : Math.pow((normalized + 0.055) / 1.055, 2.4);
}

function luminance([red, green, blue]: Rgb): number {
  return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue);
}

test("steps border loudness monotonically from outer shell panel down through sections, subgroups, and rows", async ({
  page,
}) => {
  await page.addInitScript(() => localStorage.setItem("grove.onboarding.seen", "true"));
  await page.route("**/api/grove/share-policy**", (route) =>
    route.fulfill({ json: { ttl_seconds: 604800, passcode_set: false } }),
  );
  await page.setViewportSize({ width: 1440, height: 1000 });

  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme });
    await page.goto(`/w/${FIXTURE_WORKSPACES[0].id}`);
    await page.evaluate(
      (dark) => document.documentElement.classList.toggle("dark", dark),
      theme === "dark",
    );

    const toggle = page.getByTestId("pane-toggle");
    await expect(toggle).toBeVisible();
    if ((await toggle.getAttribute("aria-pressed")) !== "true") {
      await toggle.click();
    }

    await page.getByTestId("work-panel-tab-info").click();
    await page.getByTestId("info-tab").waitFor({ state: "visible" });
    const infoEdges = await page.evaluate(() => {
      const canvas = document.createElement("canvas").getContext("2d")!;
      const rgb = (value: string): [number, number, number] => {
        canvas.clearRect(0, 0, 1, 1);
        canvas.fillStyle = value;
        canvas.fillRect(0, 0, 1, 1);
        const [r, g, b] = canvas.getImageData(0, 0, 1, 1).data;
        return [r!, g!, b!];
      };
      const shellPanel = document.querySelector<HTMLElement>('.shell-panel[data-shell-pane="side"]')!;
      const workTabs = document.querySelector<HTMLElement>(".workspace-work-tabs")!;
      const taskCard = document.querySelector<HTMLElement>('[data-testid="task-card"]')!;
      const cardRule = taskCard.querySelector<HTMLElement>('[data-slot="card-content"]')!;
      const phaseRegion = taskCard.querySelector<HTMLElement>('[data-testid="phase-meter"]')!;
      const connector = phaseRegion.querySelector<HTMLElement>("ol li span.bg-border")!;
      return {
        shell: rgb(getComputedStyle(shellPanel).borderTopColor),
        tabs: rgb(getComputedStyle(workTabs).borderBottomColor),
        card: rgb(getComputedStyle(taskCard).borderTopColor),
        cardRule: rgb(getComputedStyle(cardRule).borderTopColor),
        region: rgb(getComputedStyle(phaseRegion).borderTopColor),
        connector: rgb(getComputedStyle(connector).backgroundColor),
      };
    });

    await page.getByTestId("work-panel-tab-controls").click();
    await page.getByTestId("controls-tab").waitFor({ state: "visible" });
    await page.getByTestId("share-card").getByTestId("panel-section-toggle").click();
    const controlEdges = await page.evaluate(() => {
      const canvas = document.createElement("canvas").getContext("2d")!;
      const rgb = (value: string): [number, number, number] => {
        canvas.clearRect(0, 0, 1, 1);
        canvas.fillStyle = value;
        canvas.fillRect(0, 0, 1, 1);
        const [r, g, b] = canvas.getImageData(0, 0, 1, 1).data;
        return [r!, g!, b!];
      };
      const sessionCard = document.querySelector<HTMLElement>('[data-testid="session-card"]')!;
      const actionBtn = sessionCard.querySelector<HTMLElement>('[data-variant="outline"]')!;
      const terminalWell = sessionCard.querySelector<HTMLElement>('[data-slot="terminal-block"]')!;
      const subgroupSeam = sessionCard.querySelectorAll<HTMLElement>(".panel-group")[1]!;
      const shareSubgroupSeam = document
        .querySelector<HTMLElement>('[data-testid="share-card"]')!
        .querySelectorAll<HTMLElement>(".panel-group")[1]!;
      const mcpBadge = document
        .querySelector<HTMLElement>('[data-testid="controls-tab"]')!
        .querySelector<HTMLElement>('span[data-slot="badge"][data-variant="outline"]')!;
      return {
        card: rgb(getComputedStyle(sessionCard).borderTopColor),
        button: rgb(getComputedStyle(actionBtn).borderTopColor),
        well: rgb(getComputedStyle(terminalWell).borderTopColor),
        subgroup: rgb(getComputedStyle(subgroupSeam).borderTopColor),
        shareSubgroup: rgb(getComputedStyle(shareSubgroupSeam).borderTopColor),
        badge: rgb(getComputedStyle(mcpBadge).borderTopColor),
      };
    });

    // Distance from background datum: in dark mode louder borders have higher
    // luminance; in light mode louder borders have lower luminance.
    const sign = theme === "dark" ? 1 : -1;
    const rank = (c: Rgb) => sign * luminance(c);

    expect(luminance(infoEdges.tabs)).toBeCloseTo(luminance(infoEdges.shell), 4);
    expect(rank(infoEdges.shell)).toBeGreaterThan(rank(infoEdges.card));
    expect(rank(infoEdges.card)).toBeGreaterThan(rank(infoEdges.cardRule));
    expect(luminance(infoEdges.region)).toBeCloseTo(luminance(infoEdges.cardRule), 4);
    expect(rank(infoEdges.region)).toBeGreaterThan(rank(infoEdges.connector));

    expect(rank(controlEdges.card)).toBeGreaterThan(rank(controlEdges.button));
    expect(rank(controlEdges.button)).toBeGreaterThan(rank(controlEdges.well));
    expect(rank(controlEdges.well)).toBeGreaterThan(rank(controlEdges.subgroup));
    expect(luminance(controlEdges.shareSubgroup)).toBeCloseTo(luminance(controlEdges.subgroup), 4);
    expect(luminance(controlEdges.badge)).toBeCloseTo(luminance(controlEdges.subgroup), 4);
  }
});
