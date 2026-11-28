import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

// A filled header band put medium-weight text on the page's darkest plane in
// dark mode. The table is open: full-contrast bold headers over ruled rows.
it("renders a reply table as open ruled rows with a full-contrast header", () => {
  const source = readFileSync("components/grove/workspace/markdown-text.tsx", "utf8");
  const th = source.match(/"aui-md-th [^"]*"/)?.[0] ?? "";
  const td = source.match(/"aui-md-td [^"]*"/)?.[0] ?? "";
  expect(th).toContain("font-semibold");
  expect(th).toContain("text-content-primary");
  expect(th).toContain("border-b");
  expect(th).not.toMatch(/\bbg-/);
  expect(td).toContain("border-b");
  expect(td).not.toMatch(/border-[se]\b/);
});
