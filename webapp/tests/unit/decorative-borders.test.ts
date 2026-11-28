import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../../app/globals.css", import.meta.url), "utf8");

const theme = (selector: string) => css.slice(css.indexOf(`${selector} {`)).split("\n}")[0];

const token = (selector: string, name: string): string => {
  const match = theme(selector).match(new RegExp(`${name}:\\s*([^;]+);`));
  if (!match) throw new Error(`Missing ${name} in ${selector}`);
  return match[1].trim();
};

describe("decorative border tokens", () => {
  it("draws decorative edges opaque, straight from their source", () => {
    for (const selector of [":root", ".dark"]) {
      expect(token(selector, "--border")).toBe("var(--border-source)");
      expect(token(selector, "--surface-edge")).toBe("var(--surface-edge-source)");
      expect(token(selector, "--sidebar-border")).toBe("var(--border)");
    }
  });

  it("keeps the source colours the fills derive from", () => {
    // #e0e0e0 light (firmer, for the Linear-style planes) and #303030 dark.
    expect(token(":root", "--border-source")).toBe("oklch(0.9067 0 0)");
    expect(token(":root", "--surface-edge-source")).toBe("oklch(0.9067 0 0)");
    expect(token(".dark", "--border-source")).toBe("oklch(0.3092 0 0)");
    expect(token(".dark", "--surface-edge-source")).toBe("oklch(0.3092 0 0)");
    expect(token(":root", "--attachment-card-end")).toBe(
      "color-mix(in oklab, var(--surface-edge-source) 28%, var(--surface-raised))",
    );
    expect(token(".dark", "--attachment-card-start")).toBe(
      "color-mix(in oklab, var(--surface-edge-source) 94%, var(--foreground))",
    );
    expect(token(".dark", "--attachment-card-end")).toBe("var(--surface-edge-source)");
  });

  it("gives every interactive control the one resting control tier", () => {
    // One step past the divider in each theme, so a control's edge outranks it.
    expect(token(":root", "--edge-control")).toBe("oklch(0.8699 0 0)");
    expect(token(".dark", "--edge-control")).toBe("oklch(0.36 0 0)");
    expect(token(":root", "--input")).toBe("oklch(0.594 0.008 286)");
    expect(token(".dark", "--input")).toBe("oklch(0.56 0.008 286)");
    expect(token(":root", "--ring")).toBe("oklch(0.594 0.008 286)");
    expect(token(".dark", "--ring")).toBe("oklch(0.56 0.008 286)");

    const controls = css.slice(
      css.indexOf(':is(button, input, select, textarea, summary,'),
      css.indexOf("/* Header bands carry icon controls"),
    );
    expect(controls).toContain("--border: var(--edge-control);");
    expect(controls).toContain("--surface-edge: var(--edge-control);");
    expect(controls).not.toContain("border-color:");
    for (const selector of [
      "button",
      "input",
      "select",
      "textarea",
      "summary",
      '[role="button"]',
      '[role="tab"]',
      '[role="switch"]',
      '[role="checkbox"]',
      '[role="radio"]',
      '[role="combobox"]',
      'a[data-slot="badge"]',
    ]) {
      expect(controls).toContain(selector);
    }
  });

  it("leaves line tabs without a border-color override", () => {
    const tabs = readFileSync(new URL("../../components/assistant-ui/tabs.tsx", import.meta.url), "utf8");

    expect(tabs).toContain('line: "border-border gap-1 border-b bg-transparent pb-2"');
    expect(css).not.toContain('[data-variant="line"]');
  });
});
