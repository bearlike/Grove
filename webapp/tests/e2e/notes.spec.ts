import { expect, test, type Page } from "@playwright/test";

import { FIXTURE_WORKSPACES } from "./_fixtures";

/**
 * The Notes tab's interaction contract, against an in-memory `/notes`.
 *
 * Everything here is behaviour no unit test can see, because each case is a
 * sequence: an editor that saves as it unmounts, an empty note that is
 * discarded, a delete that waits for its Undo toast.
 */

const WS = FIXTURE_WORKSPACES[0].id;

type Note = {
  id: string;
  body: string;
  created_at: string;
  updated_at: string;
  files: { id: string; name: string; size: number }[];
};

const BODY = [
  "# Rollout plan",
  "",
  "Ship behind **one** commit.",
  "",
  "- [x] Research",
  "- [ ] Rebuild the tab",
  "- [ ] Deploy",
  "",
  "<script>window.__pwned = 1</script>",
  "",
  "[x](javascript:alert(1))",
].join("\n");

/** Serve `/notes` from memory, answering the full list as the daemon does. */
async function serveNotes(page: Page, notes: Note[] = []): Promise<string[]> {
  const calls: string[] = [];
  let made = 0;
  await page.route("**/api/grove/notes/**", async (route) => {
    const request = route.request();
    const [, noteId, files, fileId] = new URL(request.url()).pathname.split("/notes/")[1].split("/");
    const method = request.method();
    const note = notes.find((candidate) => candidate.id === noteId);
    calls.push(`${method} ${[noteId, files].filter(Boolean).join("/")}`);
    if (method === "GET" && fileId) {
      return route.fulfill({ status: 200, contentType: "application/octet-stream", body: "bytes" });
    }
    const now = new Date().toISOString();
    if (method === "POST" && !noteId) {
      made += 1;
      const id = made.toString(16).padStart(32, "0");
      notes.unshift({ id, body: request.postDataJSON().body, created_at: now, updated_at: now, files: [] });
    } else if (method === "PUT" && note) {
      note.body = request.postDataJSON().body;
      note.updated_at = now;
    } else if (method === "DELETE" && note && !files) {
      notes.splice(notes.indexOf(note), 1);
    } else if (method === "POST" && note && files) {
      note.files.push({ id: "f".repeat(32), name: request.postDataJSON().name, size: 5 });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(notes) });
  });
  return calls;
}

const count = (calls: string[], method: string): number =>
  calls.filter((call) => call.startsWith(method)).length;

const LONG = Array.from({ length: 12 }, (_, line) => `Paragraph ${line + 1} of a long note, wide enough to wrap in a narrow pane and long enough to be clamped.`).join("\n\n");

test("long notes are clamped, one opens at a time, and the editor highlights in place", async ({ page }) => {
  const at = new Date().toISOString();
  await serveNotes(page, [
    { id: "a".repeat(32), body: `# First\n\n${LONG}`, created_at: at, updated_at: at, files: [] },
    { id: "b".repeat(32), body: `# Second\n\n${LONG}`, created_at: at, updated_at: at, files: [] },
    { id: "c".repeat(32), body: "Short.", created_at: at, updated_at: at, files: [] },
  ]);
  await page.goto(`/w/${WS}`);
  await page.getByTestId("work-panel-tab-notes").click();
  const tab = page.getByTestId("notes-tab");
  const bodies = tab.getByTestId("note-body");
  const toggles = tab.getByTestId("note-toggle");
  const height = (index: number) => bodies.nth(index).evaluate((element) => element.clientHeight);

  // Only a note that hides something offers the toggle.
  await expect(toggles).toHaveCount(2);
  const clamped = await height(0);
  expect(await height(1)).toBe(clamped);

  await toggles.nth(0).click();
  await expect(bodies.nth(0)).toHaveAttribute("data-collapsed", "false");
  expect(await height(0)).toBeGreaterThan(clamped * 2);
  // Opening the second folds the first.
  await toggles.nth(1).click();
  await expect(bodies.nth(0)).toHaveAttribute("data-collapsed", "true");
  await expect(bodies.nth(1)).toHaveAttribute("data-collapsed", "false");
  expect(await height(0)).toBe(clamped);

  await test.step("the editor's two layers wrap identically", async () => {
    await tab.getByText("Paragraph 1 of").first().click();
    const editor = tab.getByRole("textbox", { name: "Note" });
    await expect(editor).toBeFocused();
    await expect(tab.locator(".note-editor .token").first()).toBeVisible();
    await editor.press("End");
    await editor.pressSequentially("\n- [ ] `code` and **bold**\n");
    await expect(tab.locator(".note-editor pre:visible")).toContainText("**bold**");
    const layers = await editor.evaluate((field: HTMLTextAreaElement) => {
      const pre = [...field.closest(".note-editor")!.querySelectorAll("pre")].find((element) => element.offsetParent)!;
      return { text: field.scrollHeight, shown: field.clientHeight, pre: pre.offsetHeight };
    });
    // Equal heights at a wrapping width mean every line broke in the same place.
    expect(layers.text).toBe(layers.shown);
    expect(layers.text).toBe(layers.pre);
    // A bold token must be exactly as wide as the plain text typed over it.
    const widths = await editor.evaluate((field: HTMLTextAreaElement) => {
      const pre = [...field.closest(".note-editor")!.querySelectorAll("pre")].find((element) => element.offsetParent)!;
      // The highlighter keeps no token names, only the inline style it applied.
      const bold = [...pre.querySelectorAll("span")].find((span) => span.textContent === "bold")!;
      const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
      let plain: Text | null = null;
      while (walker.nextNode()) {
        if (walker.currentNode.textContent!.startsWith("Paragraph 1 of")) plain = walker.currentNode as Text;
      }
      const range = document.createRange();
      range.setStart(plain!, 0);
      range.setEnd(plain!, bold.textContent!.length);
      return {
        bold: bold.getBoundingClientRect().width,
        plain: range.getBoundingClientRect().width,
        weight: getComputedStyle(bold).fontWeight,
      };
    });
    expect(Number(widths.weight)).toBeGreaterThan(400);
    expect(Math.abs(widths.bold - widths.plain)).toBeLessThan(0.5);
  });
});

test("a note is written, edited, ticked and deleted without a mode or a dialog", async ({ page }) => {
  const calls = await serveNotes(page);
  await page.goto(`/w/${WS}`);
  await page.getByTestId("work-panel-tab-notes").click();
  const tab = page.getByTestId("notes-tab");
  const editor = tab.getByRole("textbox", { name: "Note" });
  const cards = tab.getByTestId("note-card");
  await expect(tab).toContainText("No notes yet");

  await test.step("an abandoned empty note is discarded", async () => {
    await tab.getByTestId("new-note").click();
    await expect(editor).toBeFocused();
    await expect(tab.getByTestId("new-note")).toHaveCount(0);
    await editor.press("Escape");
    await expect(cards).toHaveCount(0);
    await expect(tab).toContainText("No notes yet");
    await expect.poll(() => count(calls, "DELETE")).toBe(1);
  });

  await test.step("typing saves by itself, and a file attaches to the new note", async () => {
    await tab.getByTestId("new-note").click();
    await editor.fill(BODY);
    await expect(tab.getByTestId("note-status")).toHaveText("Saved");
    expect(count(calls, "PUT")).toBe(1);
    await tab.locator("input[type=file]").setInputFiles({
      name: "shot.png",
      mimeType: "image/png",
      buffer: Buffer.from("bytes"),
    });
    await expect(tab).toContainText("shot.png");
    // The upload refreshed the note without disturbing the draft.
    await expect(editor).toHaveValue(/Deploy/);
    await editor.press("ControlOrMeta+Enter");
    await expect(editor).toHaveCount(0);
    // Closing an already-saved draft sends nothing more.
    expect(count(calls, "PUT")).toBe(1);
  });

  await test.step("Markdown renders, and nothing in it runs", async () => {
    await expect(tab.locator("h1", { hasText: "Rollout plan" })).toBeVisible();
    await expect(tab.locator("strong", { hasText: "one" })).toBeVisible();
    expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined();
    await expect(tab.locator("script")).toHaveCount(0);
    await expect(tab.locator("a[href^='javascript']")).toHaveCount(0);
  });

  await test.step("a task ticks in place, without opening the note", async () => {
    const boxes = tab.getByTestId("note-body").locator("input[type=checkbox]");
    await expect(boxes).toHaveCount(3);
    await boxes.nth(1).click();
    await expect(boxes.nth(1)).toBeChecked();
    await expect(boxes.nth(2)).not.toBeChecked();
    await expect(editor).toHaveCount(0);
  });

  await test.step("a click on the text edits it, and a tab switch keeps the draft", async () => {
    await tab.getByText("Ship behind").click();
    await expect(editor).toBeFocused();
    await expect(editor).toHaveValue(/- \[x\] Rebuild the tab/);
    await editor.pressSequentially("\n\nkept across a tab switch");
    await page.getByTestId("work-panel-tab-info").click();
    await expect(page.getByTestId("info-tab")).toBeVisible();
    await page.getByTestId("work-panel-tab-notes").click();
    await expect(tab).toContainText("kept across a tab switch");
  });

  await test.step("opening another note saves the open one", async () => {
    await tab.getByTestId("new-note").click();
    await editor.fill("Second thought.");
    // A press on the canvas closes the editor.
    await tab.click({ position: { x: 4, y: 700 } });
    await expect(editor).toHaveCount(0);
    await expect(cards).toHaveCount(2);
    await expect(cards.first()).toContainText("Second thought.");
    await tab.getByText("Second thought.").click();
    await editor.fill("Second thought, edited.");
    await tab.getByText("Ship behind").click();
    await expect(editor).toHaveCount(1);
    await expect(editor).toHaveValue(/Rollout plan/);
    await expect(cards.first()).toContainText("Second thought, edited.");
    await editor.press("Escape");
  });

  await test.step("a file opens in the viewer without opening the note", async () => {
    await tab.getByText("shot.png").click();
    await expect(page.getByTestId("artifact-viewer")).toBeVisible();
    await page.getByTestId("artifact-viewer-close").click();
    await expect(editor).toHaveCount(0);
  });

  await test.step("delete waits for its Undo toast", async () => {
    const before = count(calls, "DELETE");
    await tab.getByTestId("note-options").first().click();
    await page.getByTestId("note-delete").click();
    await expect(cards).toHaveCount(1);
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(cards).toHaveCount(2);
    expect(count(calls, "DELETE")).toBe(before);

    await tab.getByTestId("note-options").first().click();
    await page.getByTestId("note-delete").click();
    await expect(cards).toHaveCount(1);
    // Leaving the tab ends the undo window at once.
    await page.getByTestId("work-panel-tab-info").click();
    await expect.poll(() => count(calls, "DELETE")).toBe(before + 1);
    await page.getByTestId("work-panel-tab-notes").click();
    await expect(cards).toHaveCount(1);
  });
});
