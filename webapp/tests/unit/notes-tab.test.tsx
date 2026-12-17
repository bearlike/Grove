import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import type { NoteView } from "@/lib/grove/api";

// Stylesheets are the bundler's job; vitest would run them through PostCSS.
vi.mock("@assistant-ui/react-markdown/styles/dot.css", () => ({}));
vi.mock("katex/dist/katex.min.css", () => ({}));

const notesQuery = vi.hoisted(() => ({
  data: undefined as NoteView[] | undefined,
  isLoading: false,
  isError: false,
  error: new Error("daemon offline"),
  isFetching: false,
  refetch: vi.fn(),
}));

const idleMutation = () => ({ mutate: vi.fn(), isPending: false });

vi.mock("@/lib/grove/hooks", () => ({
  useNotes: () => notesQuery,
  useSaveNote: idleMutation,
  useDeleteNote: idleMutation,
  useAttachNoteFile: idleMutation,
  useDetachNoteFile: idleMutation,
  useNoteFileContent: () => ({
    data: undefined,
    isLoading: false,
    isError: false,
    error: null,
    isFetching: false,
    refetch: vi.fn(),
  }),
}));

const { NotesTab } = await import("@/components/grove/workspace/notes-tab");

function note(over: Partial<NoteView> = {}): NoteView {
  return {
    id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    body: "Remember to check the migration.",
    created_at: "2026-10-01T12:00:00Z",
    updated_at: "2026-10-01T12:00:00Z",
    files: [],
    ...over,
  };
}

function render(state: Partial<typeof notesQuery>): string {
  Object.assign(notesQuery, {
    data: undefined,
    isLoading: false,
    isError: false,
    error: new Error("daemon offline"),
    isFetching: false,
    ...state,
  });
  return renderToStaticMarkup(<NotesTab workspaceId="ws1" />);
}

describe("NotesTab", () => {
  it("renders one card per written note with its file rows, and no card for an unwritten one", () => {
    const html = render({
      data: [
        note({
          id: "11111111111111111111111111111111",
          body: "First note",
          files: [{ id: "f1", name: "trace-summary.pdf", size: 2048 }],
        }),
        note({
          id: "22222222222222222222222222222222",
          body: "",
        }),
      ],
    });

    expect(html).toContain('data-testid="notes-tab"');
    expect(html.match(/data-testid="note-card"/g)).toHaveLength(1);
    expect(html).toContain("trace-summary.pdf");
  });

  it("renders Markdown safely without script elements or javascript URLs", async () => {
    // Separate the `<script>` HTML block with a blank line: per CommonMark
    // §4.6 rule 1, a line starting with `<script` consumes the rest of that
    // line as raw HTML, which would skip parsing the link and emphasis.
    const payload = [
      note({
        body: "<script>alert(1)</script>\n\n[x](javascript:alert(1)) **bold**",
      }),
    ];
    // Warm up the lazy MarkdownText chunk inside AgentMessageBody so the second
    // static render executes the real react-markdown pipeline rather than the
    // Suspense fallback.
    render({ data: payload });
    await import("@/components/grove/workspace/markdown-text");
    await new Promise((resolve) => setTimeout(resolve, 0));

    const html = render({ data: payload });

    expect(html.toLowerCase()).not.toContain("<script");
    expect(html.toLowerCase()).not.toMatch(/href="[^"]*javascript:/);
    expect(html.toLowerCase()).not.toContain("javascript:");
    expect(html).toMatch(/<strong\b[^>]*>bold<\/strong>/);
  });

  it("renders the empty-state admonition under the new-note row", () => {
    const html = render({ data: [] });

    expect(html).toContain('data-testid="notes-tab"');
    expect(html).toContain("No notes yet");
    expect(html).toContain('data-testid="new-note"');
  });

  it("draws a note as a plain card: no header band, one options button", () => {
    const html = render({ data: [note()] });

    expect(html).not.toContain("surface-header");
    expect(html.match(/data-testid="note-options"/g)).toHaveLength(1);
    expect(html).toMatch(/data-tint="[0-5]"/);
    expect(html).not.toContain("<textarea");
  });

  it("shows a second date only for a note edited after it was written", () => {
    const written = render({ data: [note()] });
    const edited = render({ data: [note({ updated_at: "2026-10-01T12:05:00Z" })] });

    expect(written).not.toContain("edited");
    expect(edited).toContain("edited");
  });

  it("keeps data-testid='notes-tab' in both loading and error states", () => {
    const loadingHtml = render({ data: undefined, isLoading: true });
    const errorHtml = render({
      data: undefined,
      isError: true,
      error: new Error("502 Bad Gateway"),
    });

    expect(loadingHtml).toContain('data-testid="notes-tab"');
    expect(errorHtml).toContain('data-testid="notes-tab"');
    expect(errorHtml).toContain("502 Bad Gateway");
  });
});
