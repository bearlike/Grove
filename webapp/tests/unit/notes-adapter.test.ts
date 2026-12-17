import { describe, expect, it } from "vitest";

import { NOTE_TINTS, noteTints, toggleTask } from "@/lib/grove/adapters";

describe("toggleTask", () => {
  const body = [
    "# Plan",
    "- [ ] first",
    "```md",
    "- [ ] inside a fence, not a task",
    "```",
    "  1. [x] second, nested and done",
    "> - [ ] third, quoted",
    "- [link] not a task",
  ].join("\n");

  it("flips the task at a position and leaves every other line alone", () => {
    expect(toggleTask(body, 0, 3)?.split("\n")[1]).toBe("- [x] first");
    expect(toggleTask(body, 1, 3)?.split("\n")[5]).toBe("  1. [ ] second, nested and done");
    expect(toggleTask(body, 2, 3)?.split("\n")[6]).toBe("> - [x] third, quoted");
    expect(toggleTask(body, 0, 3)?.split("\n")[3]).toBe("- [ ] inside a fence, not a task");
  });

  it("writes nothing when the source and the rendered note disagree", () => {
    expect(toggleTask(body, 0, 4)).toBeNull();
    expect(toggleTask(body, 3, 3)).toBeNull();
    expect(toggleTask("no tasks here", 0, 0)).toBeNull();
  });
});

describe("noteTints", () => {
  // Newest first and six seconds apart, so every note's own tint matches its neighbour's.
  const notes = Array.from({ length: 8 }, (_, index) => ({
    id: `n${index}`,
    created_at: new Date(Date.UTC(2026, 11, 13, 9, 1, 0) - index * 6000).toISOString(),
  }));

  it("gives neighbours different tints, all inside the palette", () => {
    const tints = notes.map((note) => noteTints(notes).get(note.id) ?? -1);
    expect(tints.every((tint) => tint >= 0 && tint < NOTE_TINTS)).toBe(true);
    expect(tints.some((tint, index) => tint === tints[index + 1])).toBe(false);
    // Two notes written in the same second would collide without the step.
    const twins = [{ id: "b", created_at: notes[0].created_at }, { id: "a", created_at: notes[0].created_at }];
    expect(noteTints(twins).get("a")).not.toBe(noteTints(twins).get("b"));
  });

  it("keeps a note's tint when a newer note is added or removed", () => {
    const before = noteTints(notes.slice(1));
    const after = noteTints(notes);
    expect(notes.slice(1).every((note) => before.get(note.id) === after.get(note.id))).toBe(true);
  });
});
