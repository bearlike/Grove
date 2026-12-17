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
      expect(token(selector, "--surface-edge")).toBe("var(--border)");
      expect(token(selector, "--sidebar-border")).toBe("var(--border)");
    }
  });

  it("keeps the fill source separate from the four-tier hierarchical border ladder", () => {
    // Structural borders step strictly loudest-outermost to quietest-innermost:
    //   outer (`#c4c4c4` / `#4c4c4c`) → card (`#d5d5d5` / `#3f3f3f`) →
    //   nested subgroup (`#e2e2e2` / `#353535`) → inner row/seam (`#ebebeb` / `#2e2e2e`),
    // while `--surface-edge-source` stays pinned for attachment-card fill ramps.
    expect(token(":root", "--border-outer")).toBe("oklch(0.8203 0 0)");
    expect(token(":root", "--border-source")).toBe("oklch(0.873 0 0)");
    expect(token(":root", "--border-nested")).toBe("oklch(0.9128 0 0)");
    expect(token(":root", "--border-subtle")).toBe("oklch(0.9401 0 0)");
    expect(token(":root", "--shell-line")).toBe("var(--border-outer)");
    expect(token(":root", "--surface-edge-source")).toBe("oklch(0.9067 0 0)");

    expect(token(".dark", "--border-outer")).toBe("oklch(0.4165 0 0)");
    expect(token(".dark", "--border-source")).toBe("oklch(0.3677 0 0)");
    expect(token(".dark", "--border-nested")).toBe("oklch(0.329 0 0)");
    expect(token(".dark", "--border-subtle")).toBe("oklch(0.3012 0 0)");
    expect(token(".dark", "--shell-line")).toBe("var(--border-outer)");
    expect(token(".dark", "--surface-edge-source")).toBe("oklch(0.3092 0 0)");

    const l = (selector: string, name: string) =>
      Number(token(selector, name).match(/oklch\(([\d.]+)/)?.[1]);

    // Light borders darken outward (smaller L = louder against white/off-white):
    expect(l(":root", "--border-outer")).toBeLessThan(l(":root", "--edge-control"));
    expect(l(":root", "--edge-control")).toBeLessThan(l(":root", "--border-source"));
    expect(l(":root", "--border-source")).toBeLessThan(l(":root", "--edge-control-nested"));
    expect(l(":root", "--edge-control-nested")).toBeLessThan(l(":root", "--border-nested"));
    expect(l(":root", "--border-nested")).toBeLessThan(l(":root", "--border-subtle"));

    // Dark borders brighten outward (larger L = louder against charcoal):
    expect(l(".dark", "--border-outer")).toBeGreaterThan(l(".dark", "--edge-control"));
    expect(l(".dark", "--edge-control")).toBeGreaterThan(l(".dark", "--border-source"));
    expect(l(".dark", "--border-source")).toBeGreaterThan(l(".dark", "--edge-control-nested"));
    expect(l(".dark", "--edge-control-nested")).toBeGreaterThan(l(".dark", "--border-nested"));
    expect(l(".dark", "--border-nested")).toBeGreaterThan(l(".dark", "--border-subtle"));

    // Cascading container scopes step `--border` and `--edge-control` down on children
    // so each container's outer perimeter outranks its internal subgroups and rows.
    expect(css).toContain('[data-slot="card"] > *');
    expect(css).toContain("--border: var(--border-nested);");
    expect(css).toContain("--edge-control: var(--edge-control-nested);");
    expect(css).toContain('[data-slot="card"] [data-slot="card"] > *');
    expect(css).toContain("--border: var(--border-subtle);");
    expect(css).toContain(".panel-group + .panel-group");

    expect(token(":root", "--attachment-card-end")).toBe(
      "color-mix(in oklab, var(--surface-edge-source) 28%, var(--surface-raised))",
    );
    expect(token(".dark", "--attachment-card-start")).toBe(
      "color-mix(in oklab, var(--surface-edge-source) 94%, var(--foreground))",
    );
    expect(token(".dark", "--attachment-card-end")).toBe("var(--surface-edge-source)");
  });

  it("gives every interactive control the resting control tier, stepped down inside cards", () => {
    // Subordinate to `--border-outer`, one step firmer than `--border-source` on the page
    // and stepped down to `--edge-control-nested` inside cards so inner buttons never outrank their card.
    expect(token(":root", "--edge-control")).toBe("oklch(0.839 0 0)");
    expect(token(":root", "--edge-control-nested")).toBe("oklch(0.8945 0 0)");
    expect(token(".dark", "--edge-control")).toBe("oklch(0.3979 0 0)");
    expect(token(".dark", "--edge-control-nested")).toBe("oklch(0.3485 0 0)");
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
