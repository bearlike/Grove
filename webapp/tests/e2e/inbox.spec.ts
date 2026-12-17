import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";
import type { InboxMessageView, InboxThreadView, MailboxDirectory, MailboxFile } from "@/lib/grove/api";
import { STORAGE_STATE } from "../../playwright.config";
import { FIXTURE_INBOX_THREADS, FIXTURE_WORKSPACES } from "./_fixtures";

const WS = FIXTURE_WORKSPACES[0]!;
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const FILES: MailboxFile[] = [
  { id: "art_plan_1", name: "rollout-plan.md", source: "artifact", url: null },
  { id: "art_img_1", name: "canary-chart.png", source: "artifact", url: null },
];
const CONTACTS: MailboxDirectory = {
  protocol_version: 2, body_limit_bytes: 262_144,
  contacts: [{ address: { workspace_id: WS.id, agent: "" }, display_name: WS.title ?? WS.id, provider: "Claude Code", runtime: "host", live: true }],
};
const msg = (id: string, direction: "in" | "out", body: string, at: string, parent: string | null = null): InboxMessageView => ({
  id, in_reply_to: parent, direction, body, inbox: null, files: [], answered_by: null, created_at: at, read_at: direction === "in" ? at : null,
});
const THREADS: InboxThreadView[] = [
  { conversation: { ...FIXTURE_INBOX_THREADS[0]!.conversation, files: 2, file_previews: FILES, needs_answer: true, pinned: true, labels: ["review", "release", "bench-004"] }, messages: [{ ...FIXTURE_INBOX_THREADS[0]!.messages![0]!, files: FILES }] },
  {
    conversation: {
      ...FIXTURE_INBOX_THREADS[1]!.conversation, thread_id: "mbx_hist", subject: "Split-pane resize checks",
      messages: 5, incoming: 4, unread: 0, files: 0, file_previews: [], needs_answer: false, last_direction: "in", last_is_reply: false, preview: "Ready for review.", last_at: "2026-08-10T07:10:00Z",
    },
    messages: [
      msg("mbx_hist_0", "in", "Picking up the resize work.", "2026-08-10T06:30:00Z"),
      msg("mbx_hist_1", "in", "Started profiling resize.", "2026-08-10T06:40:00Z"),
      msg("mbx_hist_2", "out", "Check 1366px viewport too.", "2026-08-10T06:50:00Z", "mbx_hist_1"),
      msg("mbx_hist_3", "in", "Confirmed 1366x768 fits.", "2026-08-10T07:00:00Z", "mbx_hist_2"),
      msg("mbx_hist_4", "in", "Ready for review.\n\n```mermaid\nflowchart LR\n  Agent --> Inbox\n```", "2026-08-10T07:10:00Z", "mbx_hist_3"),
    ],
  },
];
const Q_ID = THREADS[0]!.conversation.thread_id;

async function openInbox(page: Page, theme: "dark" | "light"): Promise<void> {
  await page.emulateMedia({ colorScheme: theme });
  await page.addInitScript((m: "dark" | "light") => { localStorage.setItem("grove.onboarding.seen", "true"); localStorage.setItem("theme", m); }, theme);
  await page.route(/\/api\/grove\/mailboxes\/contacts(\?|$)/, (r) => r.fulfill({ json: CONTACTS }));
  await page.route(/\/api\/grove\/workspaces\/[^/]+\/artifacts\/[^/]+\/content(\?|$)/, (r) =>
    r.fulfill(r.request().url().includes("art_img") ? { contentType: "image/png", body: PNG } : { contentType: "text/markdown", body: "# Plan\n" }),
  );
  await page.route(/\/api\/grove\/mailboxes\/inbox(\/|\?|$)/, (r) => {
    if (r.request().method() === "PATCH") return r.fulfill({ json: { unread: 0 } });
    const id = new URL(r.request().url()).pathname.split("/mailboxes/inbox/")[1];
    if (!id) return r.fulfill({ json: { unread: 1, conversations: THREADS.map((t) => t.conversation), next_cursor: null } });
    const hit = THREADS.find((t) => t.conversation.thread_id === decodeURIComponent(id));
    return r.fulfill(hit ? { json: hit } : { status: 404, json: { detail: { error: "not_found" } } });
  });
  await page.goto("/inbox");
  await expect(page.locator(`.mail-surface [data-row="${Q_ID}"]`)).toBeVisible({ timeout: 60_000 });
}

async function shot(page: Page, info: TestInfo, name: string): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  const path = info.outputPath(name);
  await page.screenshot({ path, animations: "disabled" });
  await info.attach(name, { path, contentType: "image/png" });
}
async function pastePng(target: Locator, name: string): Promise<void> {
  await target.focus();
  await target.evaluate((el, f) => {
    const dt = new DataTransfer();
    dt.items.add(new File([new Uint8Array(f.bytes)], f.name, { type: "image/png" }));
    el.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt }));
  }, { name, bytes: Array.from(PNG) });
}
async function expandOlderAndPasteReply(reader: Locator, fileName: string): Promise<void> {
  await expect(reader).toContainText("Ready for review.");
  // A long thread keeps its first letter and the one before the newest in view around a count.
  await expect(reader.getByTestId("mail-letter")).toHaveCount(3);
  await expect(reader.getByTestId("mail-letter").first()).toContainText("Picking up the resize work.");
  await expect(reader.getByTestId("mail-letter").nth(1)).toContainText("Confirmed 1366x768 fits.");
  await reader.getByRole("button", { name: "2 older messages" }).click();
  await expect(reader.getByTestId("mail-letter")).toHaveCount(5);
  // Folded or open, a letter keeps its avatar and its name on the same edges.
  const heads = await reader.getByTestId("mail-letter").evaluateAll((letters) => letters.map((letter) => [
    Math.round(letter.querySelector(".mail-avatar")!.getBoundingClientRect().left),
    Math.round(letter.querySelector(".mail-avatar")!.getBoundingClientRect().width),
    Math.round(letter.querySelector(".mail-avatar + *, .mail-letter-avatar + header")!.getBoundingClientRect().left),
  ].join()));
  expect(new Set(heads).size, `letter heads: ${heads}`).toBe(1);
  const folded = reader.locator('[data-message-id="mbx_hist_2"][data-closed="true"]');
  await folded.locator("button").first().click();
  await expect(reader.locator('[data-message-id="mbx_hist_2"]')).toContainText("Check 1366px viewport too.");
  const reply = reader.getByTestId("mail-reply-textarea");
  if (!(await reply.isVisible())) {
    await reader.getByTestId("mail-reply-button").click();
    // Reply opens the card at the foot of the thread, in view and ready to type, with room under it.
    await expect(reply).toBeFocused();
    await expect(reader.getByTestId("mail-reply-editor")).toBeInViewport({ ratio: 1 });
    // Polled, since the card scrolls into place smoothly. Keeps 14rem (>= 175px, >4x the old 40px floor) below the composer.
    await expect.poll(() => reader.evaluate((el) => el.querySelector(".mail-reader-scroller")!.getBoundingClientRect().bottom - el.querySelector("[data-testid=mail-reply-editor]")!.getBoundingClientRect().bottom)).toBeGreaterThanOrEqual(175);
    expect((await reader.getByTestId("mail-reply-editor").boundingBox())!.height).toBeGreaterThanOrEqual(240);
  }
  await pastePng(reply, fileName);
  await expect(reader.getByTestId("mail-reply-editor").getByTestId("mail-file-tray")).toContainText(fileName);
}
/** How light an element's fill or text is, from 0 to 1, in whatever colour space the browser reports. */
const lightness = (target: Locator, prop: "backgroundColor" | "color" = "backgroundColor") => target.evaluate((el, name) => {
  const context = document.createElement("canvas").getContext("2d", { willReadFrequently: true })!;
  context.fillStyle = getComputedStyle(el)[name];
  context.fillRect(0, 0, 1, 1);
  const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
  return (r! + g! + b!) / 765;
}, prop);
/** Compare actual panels with the live theme, including the frameless phone layout. */
async function assertShell(page: Page, expected: number) {
  const panels = page.locator(".mail-surface .shell-panel:visible");
  await expect(panels).toHaveCount(expected);
  await expect(page.getByTestId("shell-header").filter({ visible: true })).toHaveCount(1);
  const geometry = await panels.evaluateAll((nodes) => {
    const root = getComputedStyle(document.documentElement);
    const token = (name: string) => parseFloat(root.getPropertyValue(`--shell-${name}`));
    return nodes.map((panel, index) => {
      const style = getComputedStyle(panel);
      const bounds = panel.getBoundingClientRect();
      const band = panel.querySelector<HTMLElement>(".workspace-header")!;
      return {
        framed: (parseFloat(style.borderTopWidth) > 0) === (token("edge") > 0),
        radius: parseFloat(style.borderRadius) === token("radius"),
        clipped: style.overflow === "clip",
        band: band.offsetHeight === token("band"),
        rule: parseFloat(getComputedStyle(band).borderBottomWidth) > 0,
        gap: Math.abs(bounds.top - token("gap")) < 1 && (!index ||
          Math.abs(bounds.left - nodes[index - 1]!.getBoundingClientRect().right - token("gap")) < 1),
      };
    });
  });
  for (const panel of geometry) {
    expect(panel).toEqual({ framed: true, radius: true, clipped: true, band: true, rule: true, gap: true });
  }
}

/** The page never scrolls sideways and the list never sits under the reader. */
async function assertLayoutFits(page: Page): Promise<void> {
  const res = await page.evaluate(() => {
    const [list, reader] = ["mail-index", "mail-reader"].map((id) => document.querySelector(`[data-testid="${id}"]`)?.getBoundingClientRect());
    return { overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth, apart: !list || !reader || list.right <= reader.left + 1 };
  });
  expect(res).toEqual({ overflowX: expect.any(Number), apart: true });
  expect(res.overflowX).toBeLessThanOrEqual(1);
}
/** One grid: everything in a column starts on that column's edge. */
async function assertGrid(page: Page): Promise<void> {
  const edges = await page.evaluate(() => {
    const left = (selector: string) => Math.round(document.querySelector(selector)!.getBoundingClientRect().left);
    const right = (selector: string) => Math.round(document.querySelector(selector)!.getBoundingClientRect().right);
    return {
      list: [".mail-search", ".mail-tabs [role=tab]", ".mail-row .mail-avatar"].map(left),
      dates: [".mail-search", ".mail-row-time"].map(right),
      text: [".mail-reader-subject h1", "[data-testid=mail-letter-sender]", "[data-testid=mail-letter-body]", ".mail-question-group", ".mail-file-card", "[data-testid=mail-reply-button]"].map(left),
      avatar: [".mail-letter-avatar .mail-avatar", "[data-testid=mail-back-button]"].map((s) => Math.round((left(s) + right(s)) / 2)),
      // Nothing in a letter stops short of the right margin.
      ends: ["[data-testid=mail-letter-more]", ".mail-question-group", ".mail-attachment-footer"].map(right),
      decision: [".mail-question-title > span", ".mail-question-prompt > span:nth-child(2)", ".mail-option > span", ".mail-question-note-wrap > *"].map(left),
      marks: [".mail-question-title > svg", ".mail-option > input", ".mail-question-actions > button"].map((s) => Math.round((left(s) + right(s)) / 2)),
      bands: [...document.querySelectorAll(".mail-surface .workspace-header:not(.shell-pane-toggle)")].map((band) => Math.round(band.getBoundingClientRect().bottom)),
    };
  });
  // Within a pixel: an edge at a fraction of one rounds either way.
  for (const [name, values] of Object.entries(edges)) expect(Math.max(...values) - Math.min(...values), `${name}: ${values}`).toBeLessThanOrEqual(1);
  // Gmail's tabs: one width each, a comfortable height, a glyph before the name.
  const tabs = await page.locator(".mail-tabs [role=tab]").evaluateAll((nodes) => nodes.map((node) => {
    const box = node.getBoundingClientRect();
    return { width: Math.round(box.width), height: Math.round(box.height), glyph: node.querySelector("svg") !== null };
  }));
  expect(tabs).toHaveLength(4);
  expect(new Set(tabs.map((tab) => tab.width)).size, `tab widths: ${tabs.map((tab) => tab.width)}`).toBeLessThanOrEqual(2);
  for (const tab of tabs) expect(tab.height >= 44 && tab.width >= 72 && tab.glyph, JSON.stringify(tab)).toBe(true);
  // A list row puts its avatar, sender and date on one axis, keeps one pitch between its lines,
  // has the same room above and below, and closes with a line from edge to edge.
  const row = await page.locator(".mail-row[data-row]").first().evaluate((el) => {
    const box = (selector: string) => el.querySelector(selector)!.getBoundingClientRect();
    const middle = (selector: string) => (box(selector).top + box(selector).bottom) / 2;
    const frame = el.getBoundingClientRect();
    const last = el.querySelector("[data-testid=mail-row-link]")!.getBoundingClientRect();
    return {
      axis: [".mail-avatar", ".mail-row-sender", ".mail-row-time"].map(middle),
      room: [box(".mail-avatar").top - frame.top, frame.bottom - last.bottom],
      height: frame.height,
      tops: [...new Set([".mail-row-names", ".mail-row-subject-line", ".mail-row-snippet", ".mail-row-files"].filter((s) => el.querySelector(s)).map((s) => Math.round(box(s).top)))],
      pill: el.querySelector(".mail-row-files .mail-file-label")?.getBoundingClientRect().height ?? 0,
      round: parseFloat(getComputedStyle(el.querySelector(".mail-row-files .mail-file-label") ?? el).borderRadius),
      closes: ((line) => parseFloat(line.borderBottomWidth) > 0 && line.left === "0px" && line.right === "0px")(getComputedStyle(el.parentElement!.querySelector(".mail-row:last-of-type") ?? el, "::after")),
    };
  });
  expect(Math.max(...row.axis) - Math.min(...row.axis), `row axis: ${row.axis}`).toBeLessThanOrEqual(1);
  expect(Math.abs(row.room[0]! - row.room[1]!), `row room: ${row.room}`).toBeLessThanOrEqual(1);
  expect(row.closes).toBe(true);
  const pitches = row.tops.slice(1).map((top, index) => top - row.tops[index]!);
  expect(Math.max(...pitches) - Math.min(...pitches), `line pitches: ${pitches}`).toBeLessThanOrEqual(1);
  // Gmail's pill: fully round and comfortably tall.
  expect(row.pill).toBeGreaterThanOrEqual(28);
  expect(row.round).toBeGreaterThanOrEqual(row.pill / 2);
  expect(row.height).toBeGreaterThanOrEqual(72);
}
async function checkCompose(page: Page, info: TestInfo, shotName: string, pasteName?: string): Promise<void> {
  await page.getByTestId("mail-compose-button").click();
  const compose = page.getByTestId("mail-compose-window");
  await expect(compose).toBeVisible();
  // The composer is a light sheet in both themes. As a page, its form is.
  expect(await lightness(page.locator(".mail-compose.light-sheet, .mail-compose .light-sheet").first())).toBeGreaterThan(0.95);
  // Send is the accent while it waits for a recipient, and only dims.
  const send = compose.getByTestId("mail-compose-send");
  await expect(send).toBeDisabled();
  await expect(send).toHaveCSS("opacity", "0.5");
  expect(await lightness(send)).toBeLessThan(0.6);
  await assertLayoutFits(page);
  if (pasteName) {
    await compose.getByTestId("mail-compose-to-input").click();
    await compose.getByTestId("mail-recipient-option").first().click();
    await pastePng(compose.getByTestId("mail-compose-body"), pasteName);
    await expect(compose.getByTestId("mail-file-tray")).toContainText(pasteName);
    await compose.getByTestId("mail-compose-subject").fill("Check this layout");
    await compose.getByTestId("mail-compose-body").fill("Could you review the screenshot?");
    await compose.getByTestId("mail-compose-send-menu").click();
    await expect(page.getByTestId("mail-compose-send-open")).toBeVisible();
    await page.keyboard.press("Escape");
  }
  await shot(page, info, shotName);
}
/** The window floats inside the surface, and the reader keeps room to scroll clear of it. */
async function assertComposeFloats(page: Page): Promise<void> {
  const room = await page.evaluate(() => {
    const compose = document.querySelector(".mail-compose")!;
    const surface = document.querySelector(".mail-surface")!.getBoundingClientRect();
    const box = compose.getBoundingClientRect();
    const scroller = document.querySelector(".mail-reader-scroller")!;
    return {
      floats: getComputedStyle(compose).position === "absolute" && getComputedStyle(compose).boxShadow !== "none",
      inside: box.right <= surface.right && box.left >= surface.left && Math.round(box.bottom) === Math.round(surface.bottom),
      clear: parseFloat(getComputedStyle(scroller).paddingBottom) >= box.height,
    };
  });
  expect(room).toEqual({ floats: true, inside: true, clear: true });
}

test("desktop 1920x1080: list, reader, older band, reply & compose paste", async ({ page }, info) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await openInbox(page, "dark");
  const qRow = page.locator(`[data-row="${Q_ID}"]`);
  await expect(qRow).toContainText("Needs answer");
  await expect(qRow).toContainText("rollout-plan.md");
  await assertShell(page, 1);
  await shot(page, info, "inbox-1920-list.png");
  await page.getByTestId("mail-filter-trigger").click();
  await expect(page.getByRole("menuitemcheckbox", { name: /Unread only/ })).toBeVisible();
  await shot(page, info, "inbox-1920-filters.png");
  await page.keyboard.press("Escape");
  await qRow.getByRole("checkbox").check({ force: true });
  await expect(page.getByTestId("inbox-bulk-bar")).toContainText("1 selected");
  await shot(page, info, "inbox-1920-selected.png");
  await page.getByRole("checkbox", { name: "Select all conversations" }).click();
  await page.getByRole("checkbox", { name: "Select all conversations" }).click();
  await expect(page.getByRole("tab", { name: /Inbox/ })).toHaveAttribute("data-state", "active");
  await qRow.getByTestId("mail-row-link").click();
  const reader = page.getByTestId("mail-reader");
  await expect(reader.getByTestId("mail-question-group")).toBeVisible();
  await expect(reader.getByTestId("mail-attachment-footer").first()).toBeVisible();
  await assertLayoutFits(page);
  // The thread is a light sheet on a dark page, and what sits on it reads as light theme.
  const sheet = await reader.locator(".light-sheet").evaluate((el) => {
    const light = (c: string) => { const m = c.match(/[\d.]+/g)!.map(Number); return c.startsWith("oklch") || c.startsWith("oklab") || c.startsWith("lab") ? m[0]! / (c.startsWith("lab") ? 100 : 1) : (m[0]! + m[1]! + m[2]!) / 765; };
    const of = (selector: string, prop: "color" | "backgroundColor") => light(getComputedStyle(el.querySelector(selector)!)[prop]);
    return { dark: document.documentElement.classList.contains("dark"), page: light(getComputedStyle(el).backgroundColor), body: of("[data-testid=mail-letter-body]", "color"), card: of(".mail-question-group", "backgroundColor"), link: of(".mail-link-btn", "color") };
  });
  expect(sheet.dark).toBe(true);
  expect(sheet.page).toBeGreaterThan(0.9);
  expect(sheet.card).toBeGreaterThan(0.9);
  expect(sheet.body).toBeLessThan(0.4);
  expect(sheet.link).toBeLessThan(0.6);
  // A label keeps its hue from the dark row to the light sheet, and it is not the amber of a decision.
  const hue = (root: Locator) => root.locator("[data-label-tone]").first().evaluate((el) => getComputedStyle(el).getPropertyValue("--label-hue"));
  expect(await hue(qRow)).toBe(await hue(reader.locator(".mail-reader-subject")));
  const fill = (selector: string) => qRow.locator(selector).first().evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(await fill("[data-label-tone]")).not.toBe(await fill(".mail-decision-tag"));
  await expect(qRow.locator(".mail-tag")).toHaveText(["review", "release", "+1"]);
  await expect(reader.getByTestId("mail-details-panel")).toBeVisible();
  await assertShell(page, 2);
  await assertGrid(page);
  const toggle = page.getByTestId("inbox-pane-toggle");
  const corner = await toggle.boundingBox();
  await toggle.click();
  await assertShell(page, 1);
  expect(await toggle.boundingBox()).toEqual(corner);
  await toggle.click();
  await assertShell(page, 2);
  await reader.getByTestId("mail-question-option").first().click();
  await reader.locator("textarea").first().fill("Include the rollback instructions.");
  await expect(reader.getByTestId("mail-send-answer")).toBeEnabled();
  await shot(page, info, "inbox-1920-reader.png");
  // A letter's details open over the thread, so the letter under them does not move.
  const bodyTop = () => reader.getByTestId("mail-letter-body").first().evaluate((el) => el.getBoundingClientRect().top);
  const settled = await bodyTop();
  await reader.getByTestId("mail-letter-details-toggle").first().click();
  await expect(page.getByTestId("mail-letter-details")).toContainText("Grove ID");
  expect(await bodyTop()).toBe(settled);
  await shot(page, info, "inbox-1920-letter-details.png");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("mail-letter-details")).toBeHidden();
  // A text file previews its opening lines, and hover turns the card over to Download.
  const card = reader.locator(".mail-file-card").first();
  await expect(card.locator(".mail-thumbnail")).toContainText("# Plan");
  await expect(card.getByTestId("mail-attachment-download")).toHaveCSS("opacity", "0");
  await card.hover();
  await expect(card.getByTestId("mail-attachment-download")).toHaveCSS("opacity", "1");
  await expect(card.getByTestId("mail-attachment-download")).toHaveAttribute("download", "rollout-plan.md");
  await shot(page, info, "inbox-1920-attachment-hover.png");
  await page.getByTestId("shell-sidebar-toggle").click();
  await expect(page.getByTestId("app-sidebar")).toHaveAttribute("data-collapsed", "false");
  await assertShell(page, 2);
  await shot(page, info, "inbox-1920-rail.png");
  await pastePng(reader.locator("textarea").first(), "decision.png");
  await expect(reader.getByTestId("mail-file-tray")).toContainText("decision.png");
  await reader.getByTestId("mail-letter-star").click();
  await expect(reader.getByTestId("mail-letter-star")).toHaveAttribute("aria-pressed", "true");
  await page.locator('[data-row="mbx_hist"]').getByTestId("mail-row-link").click();
  await expect(reader.getByTestId("mail-older-band")).toBeVisible();
  await shot(page, info, "inbox-1920-thread-folded.png");
  await expandOlderAndPasteReply(reader, "reply.png");
  // A diagram on the sheet draws from the sheet's tokens, not the dark page's.
  await expect(reader.locator("[data-slot=mermaid-diagram] svg .node rect").first()).toHaveCSS("fill", "rgb(255, 255, 255)");
  await shot(page, info, "inbox-1920-reply.png");
  await checkCompose(page, info, "inbox-1920-compose.png", "compose.png");
});

for (const theme of ["dark", "light"] as const) {
  test(`desktop 1366x768 (${theme}): split reader and in-flow compose`, async ({ page }, info) => {
    await page.setViewportSize({ width: 1366, height: 768 });
    await openInbox(page, theme);
    // Unread mail is bold. A read row's preview is a clear step quieter than its sender and subject.
    const unreadRow = page.locator(`[data-row="${Q_ID}"]`);
    const readRow = page.locator('[data-row="mbx_hist"]');
    for (const part of [".mail-row-sender", ".mail-row-subject"]) {
      await expect(unreadRow.locator(part)).toHaveCSS("font-weight", "600");
      await expect(readRow.locator(part)).toHaveCSS("font-weight", "400");
      const step = (await lightness(readRow.locator(part), "color")) - (await lightness(readRow.locator(".mail-row-snippet"), "color"));
      expect(theme === "dark" ? step : -step, `${part} over the preview: ${step}`).toBeGreaterThan(0.15);
    }
    // Compose inverts the page: light on dark, dark on light.
    const composeFill = await lightness(page.getByTestId("mail-compose-button"));
    expect(theme === "dark" ? composeFill > 0.85 : composeFill < 0.25, `compose fill ${composeFill}`).toBe(true);
    await page.locator(`[data-row="${Q_ID}"]`).getByTestId("mail-row-link").click();
    await expect(page.getByTestId("mail-reader")).toBeVisible();
    await assertLayoutFits(page);
    await assertShell(page, 2);
    // Gmail's list planes: in dark mode the list shell is lighter gray than an unselected near-black row,
    // and in both themes the selected row carries a blue fill (blue channel strictly above red).
    const listPlanes = await page.evaluate(({ activeId }) => {
      const rgb = (el: Element): [number, number, number] => {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 1;
        const ctx = canvas.getContext("2d")!;
        ctx.fillStyle = getComputedStyle(el).backgroundColor;
        ctx.fillRect(0, 0, 1, 1);
        const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
        return [r!, g!, b!];
      };
      return {
        shell: rgb(document.querySelector(".mail-surface .shell-panel:has(> .mail-index)")!),
        selected: rgb(document.querySelector(`[data-row="${activeId}"]`)!),
        unselected: rgb(document.querySelector('[data-row="mbx_hist"]')!),
      };
    }, { activeId: Q_ID });
    expect(listPlanes.selected[2] - listPlanes.selected[0], `selected RGB ${listPlanes.selected}`).toBeGreaterThan(20);
    if (theme === "dark") {
      expect(listPlanes.shell[0] - listPlanes.unselected[0], `shell ${listPlanes.shell} vs row ${listPlanes.unselected}`).toBeGreaterThanOrEqual(14);
    }
    // The thread is longer than the pane here, so the reply bar stays at its foot.
    const bar = await page.getByTestId("mail-reader").evaluate((el) => {
      const scroller = el.querySelector(".mail-reader-scroller")!;
      const box = el.querySelector("[data-testid=mail-reply-bar]")!.getBoundingClientRect();
      return { overflows: scroller.scrollHeight > scroller.clientHeight, atTop: scroller.scrollTop === 0, gap: Math.round(scroller.getBoundingClientRect().bottom - box.bottom), height: box.height };
    });
    expect(bar).toEqual({ overflows: true, atTop: true, gap: 0, height: expect.any(Number) });
    expect(bar.height).toBeGreaterThanOrEqual(36);
    await shot(page, info, `inbox-1366-${theme}-reader.png`);
    await assertGrid(page);
    await checkCompose(page, info, `inbox-1366-${theme}-compose.png`);
    await assertShell(page, 2);
    await assertComposeFloats(page);
    await page.getByRole("button", { name: "Pop out", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "New message" })).toBeVisible();
    await shot(page, info, `inbox-1366-${theme}-popout.png`);
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Minimize", exact: true }).click();
    await expect(page.getByTestId("mail-compose-dock")).toBeVisible();
  });
}

test("phone 390x844: list, reader, older band, reply paste, compose", async ({ browser, baseURL }, info) => {
  const ctx = await browser.newContext({ baseURL, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, storageState: STORAGE_STATE });
  const page = await ctx.newPage();
  try {
    await openInbox(page, "dark");
    await expect(page.getByTestId("mail-reader")).toHaveCount(0);
    await assertLayoutFits(page);
    await assertShell(page, 1);
    await shot(page, info, "inbox-390-list.png");
    await page.locator('[data-row="mbx_hist"]').getByTestId("mail-row-link").click();
    const reader = page.getByTestId("mail-reader");
    await expect(reader).toBeVisible();
    await expect(page.getByTestId("mail-index")).toHaveCount(0);
    await expandOlderAndPasteReply(reader, "phone.png");
    await assertLayoutFits(page);
    await shot(page, info, "inbox-390-reader.png");
    await reader.getByTestId("mail-details-toggle").click();
    await expect(reader.getByTestId("mail-details-panel")).toBeVisible();
    await expect(reader.getByTestId("mail-reader-toolbar")).toBeHidden();
    await shot(page, info, "inbox-390-details.png");
    await reader.getByTestId("mail-details-close").click();
    await page.setViewportSize({ width: 320, height: 568 });
    await assertLayoutFits(page);
    const toolbar = reader.getByTestId("mail-reader-toolbar");
    await expect.poll(() => toolbar.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await page.setViewportSize({ width: 390, height: 844 });
    await reader.getByTestId("mail-back-button").click();
    await checkCompose(page, info, "inbox-390-compose.png");
    await assertShell(page, 1);
    await expect(page.getByTestId("mail-compose-window").getByTestId("shell-sidebar-sheet")).toBeVisible();
  } finally { await ctx.close(); }
});
