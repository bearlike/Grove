import { TextMessagePartProvider } from "@assistant-ui/react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";

import { MarkdownText, mathPreprocess } from "@/components/grove/workspace/markdown-text";

// Stylesheets are the bundler's job; vitest would run them through PostCSS.
vi.mock("@assistant-ui/react-markdown/styles/dot.css", () => ({}));
vi.mock("katex/dist/katex.min.css", () => ({}));

const render = (text: string) =>
  renderToStaticMarkup(
    <TextMessagePartProvider text={text}>
      <MarkdownText />
    </TextMessagePartProvider>,
  );

it("draws dollar and bracket LaTeX as KaTeX, inline and display", () => {
  const html = render("Euler $e^{i\\pi}+1=0$ and \\(a^2\\)\n\n\\[\n\\frac{a}{b}\n\\]");
  expect(html.match(/class="katex"/g)).toHaveLength(3);
  expect(html).toContain("katex-display");
  expect(html).not.toContain("\\frac{a}{b}\n");
});

it("leaves prices and code as written", () => {
  expect(mathPreprocess("costs $5 and $7")).toBe("costs \\$5 and \\$7");
  const fence = '```sh\nsed "s/\\(a\\)/\\1/"\n```';
  expect(mathPreprocess(fence)).toBe(fence);
  expect(render("costs $5 and $7")).not.toContain("katex");
});
