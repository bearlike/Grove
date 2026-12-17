import { describe, expect, it } from "vitest";

import {
  artifactDetail,
  artifactFaviconUrl,
  artifactHref,
  artifactIsDiagram,
  artifactName,
  artifactViewerType,
  artifactsInOrder,
} from "@/lib/grove/adapters";
import type { ArtifactRef } from "@/lib/grove/api";

const file = (target: string, title: string | null = null): ArtifactRef => ({
  id: "0123456789ab",
  kind: "file",
  target,
  title,
});
const link = (target: string, title: string | null = null): ArtifactRef => ({
  id: "ba9876543210",
  kind: "link",
  target,
  title,
});

describe("artifactName", () => {
  it("prefers the agent's own title", () => {
    expect(artifactName(file("/repo/docs/plan.md", "The plan"))).toBe("The plan");
  });
  it("falls back to the file name, and to the host for a link", () => {
    expect(artifactName(file("/repo/docs/plan.md"))).toBe("plan.md");
    expect(artifactName(link("https://notes.example.com/p/8f3a?v=2"))).toBe("notes.example.com");
  });
});

describe("artifactDetail", () => {
  const roots = ["/repo/.grove/worktrees/w1", "/repo"];
  it("shows a path relative to the most specific root that contains it", () => {
    expect(artifactDetail(file("/repo/.grove/worktrees/w1/docs/plan.md"), roots)).toBe("docs/plan.md");
    expect(artifactDetail(file("/repo/README.md"), roots)).toBe("README.md");
  });
  it("does not treat a sibling directory sharing a prefix as inside the root", () => {
    expect(artifactDetail(file("/repo-other/x.md"), roots)).toBe("/repo-other/x.md");
  });
  it("keeps a file elsewhere and a link as attached", () => {
    expect(artifactDetail(file("/tmp/report.html"), roots)).toBe("/tmp/report.html");
    expect(artifactDetail(link("https://example.com/d"), roots)).toBe("https://example.com/d");
  });
});

describe("artifactFaviconUrl", () => {
  it("asks the linked site itself, keeping a port", () => {
    expect(artifactFaviconUrl(link("https://git.example.com:3000/a/b"))).toBe(
      "https://git.example.com:3000/favicon.ico",
    );
  });
  it("is null for a file and for a target that is not an http(s) URL", () => {
    expect(artifactFaviconUrl(file("/repo/a.md"))).toBeNull();
    expect(artifactFaviconUrl(link("javascript://x"))).toBeNull();
    expect(artifactFaviconUrl(link("not a url"))).toBeNull();
  });
});

describe("artifactIsDiagram", () => {
  it("is true only for a .drawio FILE", () => {
    expect(artifactIsDiagram(file("/repo/Arch.DRAWIO"))).toBe(true);
    expect(artifactIsDiagram(file("/repo/plan.md"))).toBe(false);
    expect(artifactIsDiagram(link("https://example.com/a.drawio"))).toBe(false);
  });
});

describe("artifactViewerType", () => {
  it("lets a name the viewer already renders decide for itself", () => {
    expect(artifactViewerType("plan.md")).toBeUndefined();
    expect(artifactViewerType("prompt.j2.md")).toBeUndefined();
    expect(artifactViewerType("Makefile")).toBeUndefined();
    expect(artifactViewerType("odd.constructor")).toBeUndefined();
  });
  it("renders a diff and JSON Lines as the format that shows them properly", () => {
    expect(artifactViewerType("change.DIFF")).toBe("patch");
    expect(artifactViewerType("events.jsonl")).toBe("json");
    expect(artifactViewerType("events.ndjson")).toBe("json");
  });
  it("reads a Jinja template as the file it produces, or as text", () => {
    expect(artifactViewerType("plan.md.j2")).toBe("md");
    expect(artifactViewerType("nginx.yaml.jinja2")).toBe("yaml");
    expect(artifactViewerType("change.diff.j2")).toBe("patch");
    expect(artifactViewerType("prompt.j2")).toBe("txt");
  });
});

describe("artifactHref", () => {
  it("opens a file on its own page in the app, by id and never by path", () => {
    expect(artifactHref("ws 1", file("/repo/docs/plan.md"))).toBe("/w/ws%201/artifacts/0123456789ab");
  });
  it("opens a link at its own URL", () => {
    expect(artifactHref("ws1", link("https://example.com/d?x=1"))).toBe("https://example.com/d?x=1");
  });
});

describe("artifactsInOrder", () => {
  const a: ArtifactRef = { id: "aaaaaaaaaaaa", kind: "file", target: "/repo/a.md", title: null };
  const b: ArtifactRef = { id: "bbbbbbbbbbbb", kind: "link", target: "https://example.com/b", title: null };
  const c: ArtifactRef = { id: "cccccccccccc", kind: "file", target: "/repo/c.md", title: null };

  it("puts the last one attached first and leaves the stored list alone", () => {
    const stored = [a, b, c];
    expect(artifactsInOrder(stored).map((ref) => ref.id)).toEqual([c.id, b.id, a.id]);
    expect(stored[0]).toBe(a);
  });

  it("lifts pinned rows to the top, newest first within each group", () => {
    expect(artifactsInOrder([a, b, c], [a.id, b.id]).map((ref) => ref.id)).toEqual([b.id, a.id, c.id]);
    // A pin naming nothing changes nothing.
    expect(artifactsInOrder([a, b], ["ffffffffffff"]).map((ref) => ref.id)).toEqual([b.id, a.id]);
  });
});
