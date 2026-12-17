/** A task-list item's marker at a line start: quote marks, a list bullet, then `[ ]` or `[x]`. */
const TASK = /^(\s*(?:>\s*)*(?:[-*+]|\d+[.)])\s+\[)([ xX])(\]\s)/;

/** A code fence's opening or closing line. */
const FENCE = /^\s*(`{3,}|~{3,})/;

/**
 * Tick or untick one task-list item in a note's Markdown.
 *
 * The rendered note knows only which checkbox was clicked, by position, so the
 * source's task items are counted the same way and the two counts must agree
 * before anything is written.
 * shortcut: indented code blocks and fence lengths are not parsed, the count check covers them; parse with remark if that check starts refusing real notes.
 *
 * @param body The note's Markdown source.
 * @param index Which task item to flip, counting from zero in document order.
 * @param rendered How many checkboxes the rendered note shows.
 * @returns The Markdown with that item flipped, or null when the source's task
 *   items do not line up with the rendered ones.
 */
export function toggleTask(body: string, index: number, rendered: number): string | null {
  const lines = body.split("\n");
  const tasks: number[] = [];
  let fence: string | null = null;
  lines.forEach((line, at) => {
    const mark = FENCE.exec(line)?.[1]?.[0];
    if (mark && (fence === null || fence === mark)) fence = fence === null ? mark : null;
    else if (fence === null && TASK.test(line)) tasks.push(at);
  });
  const at = tasks[index];
  if (at === undefined || tasks.length !== rendered) return null;
  lines[at] = lines[at].replace(TASK, (_, before: string, state: string, after: string) =>
    `${before}${state === " " ? "x" : " "}${after}`,
  );
  return lines.join("\n");
}

/** How many background tints a note card can take. `globals.css` declares one hue per index. */
export const NOTE_TINTS = 6;

/**
 * Pick each note's background tint from when it was written.
 *
 * The tint comes from the note's own creation time, so it stays with the note
 * when others are added or deleted. A note that would match the one written
 * just before it takes the next tint, so neighbours always differ.
 *
 * @param notes The workspace's notes, newest first, as the daemon lists them.
 * @returns Each note id's tint index, from zero up to `NOTE_TINTS`.
 */
export function noteTints(notes: readonly { id: string; created_at: string }[]): Map<string, number> {
  const tints = new Map<string, number>();
  let older = -1;
  for (const note of notes.toReversed()) {
    const own = Math.floor(Date.parse(note.created_at) / 1000) % NOTE_TINTS;
    older = own === older ? (own + 1) % NOTE_TINTS : own;
    tints.set(note.id, older);
  }
  return tints;
}
