import { describe, expect, it, vi } from "vitest";
import { clipboardPastedFiles, handleMailPaste, stageMailFiles } from "@/components/grove/inbox/use-mail-files";
import { MAX_ATTACHMENT_BYTES, MAX_MAIL_FILES, REMOTE_FILE_HINT } from "@/lib/grove/adapters";

const image = new File(["png"], "shot.png", { type: "image/png" });
const item = { kind: "file", getAsFile: () => image };

describe("Mail clipboard", () => {
  it("uses files once, falling back to items when needed", () => {
    expect(clipboardPastedFiles({ files: [image], items: [item] })).toEqual([image]);
    expect(clipboardPastedFiles({ items: [item] })).toEqual([image]);
  });

  it("leaves ordinary text alone and explains blocked file pastes", () => {
    const files = { addFiles: vi.fn(), reportError: vi.fn() };
    const preventDefault = vi.fn();
    const blocked = { files, canAttach: false, blockedMessage: REMOTE_FILE_HINT };
    handleMailPaste({ clipboardData: { files: [] }, preventDefault }, blocked);
    expect(preventDefault).not.toHaveBeenCalled();
    handleMailPaste({ clipboardData: { files: [image] }, preventDefault }, blocked);
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(files.reportError).toHaveBeenCalledWith(REMOTE_FILE_HINT);
    expect(files.addFiles).not.toHaveBeenCalled();
  });

  it("replaces reminders once and rejects an oversized batch without staging part of it", () => {
    const reminder = { id: "draft", file: null, name: image.name, size: image.size, state: "missing" as const };
    const result = stageMailFiles([reminder], [image, image]);
    expect(result.ok && result.items.map((entry) => entry.file)).toEqual([image, image]);
    expect(stageMailFiles([], Array(MAX_MAIL_FILES + 1).fill(image)).ok).toBe(false);
    const large = new File([], "large.png");
    Object.defineProperty(large, "size", { value: MAX_ATTACHMENT_BYTES + 1 });
    expect(stageMailFiles([], [image, large]).ok).toBe(false);
  });
});
