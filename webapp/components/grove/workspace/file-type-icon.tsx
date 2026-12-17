import type { ReactNode } from "react";
import { DEFAULT_FILE, getIconForFile } from "vscode-icons-js";

import { AppIcon } from "@/components/grove/app-icon";
import { cn } from "@/lib/utils";

const MARKDOWN_ICON = "mdi:language-markdown";
const MARKDOWN_FILES = new Set([
  "file_type_markdown.svg",
  "file_type_mdx.svg",
  "file_type_light_mdx.svg",
]);
const MARKDOWN_BADGE_PATH =
  "M20.56 18H3.44C2.65 18 2 17.37 2 16.59V7.41C2 6.63 2.65 6 3.44 6h17.12c.79 0 1.44.63 1.44 1.41v9.18c0 .78-.65 1.41-1.44 1.41M6.81 15.19v-3.66l1.92 2.35l1.92-2.35v3.66h1.93V8.81h-1.93l-1.92 2.35l-1.92-2.35H4.89v6.38zM19.69 12h-1.92V8.81h-1.92V12h-1.93l2.89 3.28z";

/**
 * Solid filled Markdown badge (`M↓` cut out of a rounded card).
 *
 * `vscode-icons:file-type-markdown` is a hollow 1px `#755838` wireframe box
 * that disappears against dark surfaces and looks thin at 16px; drawing one
 * filled badge inline keeps Inbox file pills/cards and workspace session file
 * attachments identical in both themes without a network fetch.
 */
export function MarkdownBadgeIcon({
  className = "size-4 shrink-0",
  "data-testid": testId,
}: {
  readonly className?: string;
  readonly strokeWidth?: number;
  readonly "data-testid"?: string;
}): ReactNode {
  return (
    <svg
      aria-hidden
      viewBox="0 0 24 24"
      fill="currentColor"
      className={cn("markdown-file-icon", className)}
      data-testid={testId}
    >
      <path d={MARKDOWN_BADGE_PATH} />
    </svg>
  );
}

/**
 * A file's type as its coloured VS Code icon — the artwork every editor user
 * already reads at a glance, with a filled badge for Markdown.
 *
 * `vscode-icons-js` is the VS Code extension's own filename → icon table
 * (extensions, exact names like `package.json`, dotfiles), and Iconify's
 * `vscode-icons` set is that extension's artwork under the same names, which
 * `AppIcon` already renders. Markdown (`file_type_markdown.svg`) maps to a
 * solid filled badge instead of the set's hollow brown outline.
 *
 * A name the table does not know gets the set's own generic page, never a
 * lookalike of some other language.
 */
export function fileIconSlug(path: string): string {
  const name = path.slice(path.lastIndexOf("/") + 1);
  // `file_type_reactts.svg` → `vscode-icons:file-type-reactts`. The package
  // answers every name (its generic page included) and types `undefined` only
  // nominally; the fallback narrows that to its own default.
  const file = getIconForFile(name) ?? DEFAULT_FILE;
  if (MARKDOWN_FILES.has(file)) return MARKDOWN_ICON;
  return `vscode-icons:${file.replace(/\.svg$/, "").replaceAll("_", "-")}`;
}

export function FileTypeIcon({ path }: { path: string }) {
  const slug = fileIconSlug(path);
  if (slug === MARKDOWN_ICON) {
    return <MarkdownBadgeIcon className="size-4 shrink-0" data-testid="file-type-icon" />;
  }
  return <AppIcon slug={slug} className="size-4 shrink-0" data-testid="file-type-icon" />;
}
