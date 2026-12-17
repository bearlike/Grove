import { expect, test, type Page } from "@playwright/test";

import { FIXTURE_PEEK } from "./_fixtures";
import type { ArtifactRef, WorkspacePeekView } from "@/lib/grove/api";

const id = FIXTURE_PEEK.state.id;
const worktree = FIXTURE_PEEK.state.worktree_path;

const plan: ArtifactRef = {
  id: "aaaaaaaaaaaa",
  kind: "file",
  target: `${worktree}/docs/plan.md`,
  title: "The plan",
};
const doc: ArtifactRef = {
  id: "bbbbbbbbbbbb",
  kind: "link",
  target: "https://docs.example.test/design/42",
  title: null,
};

function peekWith(refs: readonly ArtifactRef[]): WorkspacePeekView {
  const peek = structuredClone(FIXTURE_PEEK);
  peek.state.artifact_refs = [...refs];
  return peek;
}

async function openInfo(page: Page, refs: readonly ArtifactRef[]): Promise<void> {
  await page.route("**/api/grove/workspaces/*/peek", (route) =>
    route.fulfill({ json: peekWith(refs) }),
  );
  // The favicon is a third-party image; a spec must not reach the network for it.
  await page.route("https://docs.example.test/**", (route) => route.abort());
  await page.goto(`/w/${id}`);
  await expect(page.getByTestId("work-panel")).toBeVisible();
  await page.getByTestId("work-panel-tab-info").click();
  await expect(page.getByTestId("info-tab")).toBeVisible();
}

test("a workspace with nothing attached mounts no Artifacts card on Info", async ({ page }) => {
  await openInfo(page, []);
  await expect(page.getByTestId("tickets-card").or(page.getByTestId("tickets-empty"))).toBeAttached();
  await expect(page.getByTestId("artifacts-card")).toHaveCount(0);
});

test("artifacts list under Tickets, a link opens out, and a file renders in the viewer", async ({
  page,
}) => {
  await page.route("**/api/grove/workspaces/*/artifacts/*/content", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/octet-stream",
      body: "# Rollout plan\n\nShip the **artifact** card.\n",
    }),
  );
  await openInfo(page, [doc, plan]);

  const card = page.getByTestId("artifacts-card");
  await expect(card.getByTestId("artifact-count")).toHaveText("2 attached");
  const rows = card.getByTestId("artifact-row");
  await expect(rows).toHaveCount(2);

  // The file shows the agent's title over a path RELATIVE to the checkout,
  // never the host's absolute one, with a file-type icon.
  await expect(rows.nth(0)).toContainText("The plan");
  await expect(rows.nth(0)).toContainText("docs/plan.md");
  await expect(rows.nth(0)).not.toContainText(worktree);
  await expect(rows.nth(0).getByTestId("file-type-icon")).toHaveCount(1);

  // The link is a real anchor to a new tab, and a dead favicon falls back to a mark.
  await expect(rows.nth(1)).toHaveAttribute("href", doc.target);
  await expect(rows.nth(1)).toHaveAttribute("target", "_blank");
  await expect(rows.nth(1).getByTestId("artifact-link-icon")).toBeVisible();

  // It sits directly after the tickets surface in the tab's reading order.
  const order = await page.getByTestId("info-tab").evaluate((tab) =>
    [...tab.children].map((child) =>
      child.matches('[data-testid^="tickets-"]') || child.querySelector('[data-testid^="tickets-"]')
        ? "tickets"
        : ((child as HTMLElement).dataset.testid ?? ""),
    ),
  );
  expect(order[order.indexOf("tickets") + 1]).toBe("artifacts-card");

  await rows.nth(0).click();
  const viewer = page.getByTestId("artifact-viewer");
  await expect(viewer).toBeVisible();
  // Rendered Markdown, not the source: the heading text without its `#`.
  await expect(viewer.getByRole("heading", { name: "Rollout plan" })).toBeVisible({ timeout: 60_000 });
  await expect(viewer.getByText("# Rollout plan")).toHaveCount(0);
});

test("a right-click offers the row's actions, and a file opens on a page of its own", async ({
  page,
}) => {
  let reads = 0;
  await page.route("**/api/grove/workspaces/*/artifacts/*/content", (route) => {
    reads += 1;
    // The second read is conditional: an unchanged file answers 304.
    if (route.request().headers()["if-none-match"] === '"v1"') return route.fulfill({ status: 304 });
    return route.fulfill({
      status: 200,
      contentType: "application/octet-stream",
      headers: { etag: '"v1"' },
      body: "# Rollout plan\n\nShip the **artifact** card.\n",
    });
  });
  await page.route(`**/api/grove/workspaces/${id}`, (route) =>
    route.fulfill({ json: peekWith([doc, plan]).state }),
  );
  await page.route("**/api/grove/workspaces/*/artifacts", (route) =>
    route.fulfill({
      json: [
        { ...doc, modified_at: null },
        { ...plan, modified_at: new Date(Date.now() - 5 * 60_000).toISOString() },
      ],
    }),
  );
  await openInfo(page, [doc, plan]);

  const rows = page.getByTestId("artifact-row");
  // A file shows when it last changed; a link has no such time.
  await expect(rows.nth(0).getByTestId("artifact-modified")).toContainText("5m ago");
  await expect(rows.nth(1).getByTestId("artifact-modified")).toHaveCount(0);
  await rows.nth(0).click({ button: "right" });
  const menu = page.getByTestId("artifact-row-menu");
  await expect(menu.getByRole("menuitem")).toHaveText([
    "Open in new tab",
    "Edit title…",
    "Pin to top",
    "Remove…",
  ]);
  await expect(menu.getByRole("menuitem", { name: "Open in new tab" })).toHaveAttribute(
    "href",
    `/w/${id}/artifacts/${plan.id}`,
  );
  await page.keyboard.press("Escape");
  // Remove asks which: the reference alone, or the file as well.
  await menu.getByRole("menuitem", { name: "Remove…" }).click();
  const dialog = page.getByTestId("artifact-remove-dialog");
  await expect(dialog.getByTestId("artifact-remove-reference")).toHaveText("Remove reference");
  await expect(dialog.getByTestId("artifact-remove-delete")).toHaveText("Delete file");
  await page.keyboard.press("Escape");

  await page.goto(`/w/${id}/artifacts/${plan.id}`);
  const artifactPage = page.getByTestId("artifact-page");
  await expect(artifactPage.getByRole("heading", { name: "Rollout plan" })).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("shell-header")).toContainText("The plan");
  await expect(page.getByTestId("shell-header-parent")).toHaveAttribute("href", `/w/${id}`);

  // Auto-refresh polls with the version it holds, and an unchanged file keeps the document.
  const before = reads;
  await page.getByTestId("artifact-viewer-auto").click();
  await expect(page.getByTestId("artifact-viewer-auto")).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => reads, { timeout: 15_000 }).toBeGreaterThan(before);
  await expect(artifactPage.getByRole("heading", { name: "Rollout plan" })).toBeVisible();
});
