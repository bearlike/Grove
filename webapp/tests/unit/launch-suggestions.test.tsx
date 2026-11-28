import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { LAUNCH_PRESETS } from "@/components/grove/launch/launch-presets";
import { LaunchSuggestions } from "@/components/grove/launch/launch-suggestions";

describe("the landing suggestions", () => {
  const markup = renderToStaticMarkup(<LaunchSuggestions onTry={() => {}} />);

  it("draws the presets as compact chips with no promotional heading or Try buttons", () => {
    expect(markup).not.toContain("See what Grove can do");
    expect(markup).not.toContain("launch-try-");
    expect(LAUNCH_PRESETS).toHaveLength(3);
    for (const { id, title, description } of LAUNCH_PRESETS) {
      expect(markup).toContain(`data-testid="launch-suggestion-${id}"`);
      expect(markup).toContain(`>${title}<`);
      expect(markup).toContain(`title="${description}"`);
    }
  });

  it("offers actionable coding prompts with distinct ids", () => {
    expect(new Set(LAUNCH_PRESETS.map(({ id }) => id)).size).toBe(LAUNCH_PRESETS.length);
    for (const { prompt, description } of LAUNCH_PRESETS) {
      expect(prompt.length).toBeGreaterThan(description.length);
    }
  });

  it("gives each chip a coloured mark and title", () => {
    const tones = LAUNCH_PRESETS.map(({ tone }) => tone);
    expect(new Set(tones).size).toBe(tones.length);
    for (const tone of tones) expect(tone).toMatch(/^text-chart-[1-5]$/);
    const marks = markup.match(/<svg[^>]*data-slot="launch-suggestion-mark"[^>]*>/g) ?? [];
    expect(marks).toHaveLength(LAUNCH_PRESETS.length);
    for (const mark of marks) expect(mark).toMatch(/class="[^"]*\bsize-4\b[^"]*\btext-chart-[1-5]\b/);
    const titles = markup.match(/<span[^>]*data-slot="launch-suggestion-title"[^>]*>/g) ?? [];
    expect(titles).toHaveLength(LAUNCH_PRESETS.length);
  });

  it("renders each preset as a filled tile button with the theme hooks", () => {
    const chips = markup.match(/<button[^>]*data-testid="launch-suggestion-[^"]*"[^>]*>/g) ?? [];
    expect(chips).toHaveLength(LAUNCH_PRESETS.length);
    for (const chip of chips) expect(chip).toMatch(/\brounded-lg\b/);
    expect(markup).toContain("launch-suggestions");
    expect(markup).toContain("launch-suggestion ");
  });
});

describe("Try on the landing surface", () => {
  const surface = readFileSync("components/grove/launch/launch-surface.tsx", "utf8");
  const start = surface.indexOf("const tryPreset");
  const body = surface.slice(start, surface.indexOf("return (", start));

  it("fills an empty brief, joins a typed one, focuses the editor, and never submits", () => {
    expect(start).toBeGreaterThan(-1);
    expect(body).toContain("launch.setPrompt((current) =>");
    expect(body).toMatch(/current\.trim\(\) \? `\$\{current\.trimEnd\(\)\}\\n\\n\$\{prompt\}` : prompt/);
    expect(body).toContain(".focus()");
    expect(body).not.toContain("submit");
  });

  it("takes its presets from the one list", () => {
    expect(surface).toContain("<LaunchSuggestions onTry={tryPreset} />");
    expect(surface).not.toContain("LAUNCH_PRESETS");
  });
});
