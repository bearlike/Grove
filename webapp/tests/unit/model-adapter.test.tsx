import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AppIcon, isIconSlug } from "@/components/grove/app-icon";
import {
  ModelRowBody,
  enrichedCatalog,
  modelOptions,
  modelRows,
  parseModelPickerPrefs,
  type ModelPickerPrefs,
  type ScoredModelOption,
} from "@/components/grove/model-option";
import {
  contextWindowLabel,
  modelIconSlug,
  modelTier,
  modelLabel,
  modelNamespace,
} from "@/lib/grove/adapters/model";

// A real gateway catalog AS THE ENGINE OFFERS IT, and a real Codex one. Both
// shapes matter: the fold must fire on the first and must NOT fire on the
// second. Note no `x` / `x[1m]` pair appears — `resolve_models` folds the
// redundant half out before any client sees the catalog, so a fixture carrying
// both halves would describe a list nothing produces.
const GATEWAY = [
  "anthropic-deepseek-v4-pro[1m]",
  "anthropic-fable-5-1",
  "anthropic-gpt-6-astra",
  "anthropic-opus-5",
  "anthropic-qwen3.7-max",
];
const CODEX = ["gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.5"];

describe("modelNamespace", () => {
  it("folds a vendor prefix every id shares", () => {
    expect(modelNamespace(GATEWAY)).toBe("anthropic-");
  });

  it("refuses a fold that would leave a remainder starting with a digit", () => {
    // `gpt-` is shared, but `6-astra` is not a model anyone would recognise.
    expect(modelNamespace(CODEX)).toBe("");
  });

  it("never folds half a word, and never a whole id", () => {
    expect(modelNamespace(["fable", "fable-5"])).toBe("");
    expect(modelNamespace(["opus", "opus-5", "opus-4"])).toBe("");
    expect(modelNamespace(["only-one"])).toBe("");
  });

  it("folds the gateway prefix even when a curated catalog mixes in bare aliases", () => {
    // The claude-litellm roster: aliases beside `anthropic-` ids. One bare id
    // used to disable the fold for every row.
    const curated = ["opus", "sol", "anthropic-qwen-max[1m]", "anthropic-grok-4.7", "flint:40b-a2b", "anthropic-qwen3.8:27b"];
    const namespace = modelNamespace(curated);
    expect(namespace).toBe("anthropic-");
    expect(curated.map((id) => modelLabel(id, namespace))).toEqual(["Opus", "Sol", "Qwen-Max", "grok-4.7", "flint:40b-a2b", "qwen3.8:27b"]);
  });

  it("folds on slash and colon separators too", () => {
    expect(modelNamespace(["openai/gpt-6", "openai/o4-mini"])).toBe("openai/");
  });
});

describe("modelLabel", () => {
  it("strips the namespace and leaves versioned ids verbatim", () => {
    expect(modelLabel("anthropic-opus-5", "anthropic-")).toBe("opus-5");
    expect(modelLabel("gpt-6-astra")).toBe("gpt-6-astra");
    // The `[1m]` marker is the ONE thing besides the namespace that a label
    // drops — it is wire syntax rather than part of the name, and the row
    // states the window in words underneath. See the marker block below.
    expect(modelLabel("anthropic-opus-5[1m]", "anthropic-")).toBe("opus-5");
  });

  it("capitalises only a bare all-letter alias", () => {
    expect(modelLabel("fable")).toBe("Fable");
    expect(modelLabel("my-model name")).toBe("My-Model Name");
    expect(modelLabel("claude-opus-4-20250514")).toBe("claude-opus-4-20250514");
  });

  it("ignores a namespace the id does not carry", () => {
    expect(modelLabel("gpt-6-astra", "anthropic-")).toBe("gpt-6-astra");
  });
});

describe("modelTier", () => {
  it("recognises a gateway's routing tiers: a bare size word as the whole family", () => {
    // `anthropic-small[1m]` proxies across providers in one model class; it
    // has no vendor and must not borrow one. The tier IS its identity.
    expect(modelTier("anthropic-small[1m]")).toBe("small");
    expect(modelTier("anthropic-medium[1m]")).toBe("medium");
    expect(modelTier("anthropic-large[1m]")).toBe("large");
    expect(modelTier("anthropic-xlarge[1m]")).toBe("xlarge");
    expect(modelTier("xlarge")).toBe("xlarge");
  });

  it("does not take a size word that qualifies a REAL vendor model", () => {
    expect(modelTier("whisper-large-v3-turbo")).toBeNull();
    expect(modelTier("text-embedding-3-small")).toBeNull();
    expect(modelTier("anthropic-qwen3.8-max-preview[1m]")).toBeNull();
    expect(modelTier("anthropic-opus[1m]")).toBeNull();
  });
});

describe("modelIconSlug", () => {
  it("resolves the family word inside a gateway id, product before vendor", () => {
    expect(modelIconSlug("anthropic-deepseek-v4-pro")).toBe("logos:deepseek-icon");
    expect(modelIconSlug("anthropic-gpt-6-astra")).toBe("simple-icons:openai");
    expect(modelIconSlug("anthropic-glm-5.2")).toBe("thesvg-color:zhipu");
    expect(modelIconSlug("anthropic-qwen3.7-max[1m]")).toBe("logos:qwen-icon");
    expect(modelIconSlug("anthropic-opus-5")).toBe("logos:claude-icon");
    expect(modelIconSlug("fable")).toBe("logos:claude-icon");
  });

  it("resolves the GPT shorthand aliases as whole words only", () => {
    for (const id of ["sol", "terra", "luna", "astra", "anthropic-luna", "gpt-6.1-sol-reason-high"]) {
      expect(modelIconSlug(id)).toBe("simple-icons:openai");
    }
    // A family word that merely CONTAINS an alias is not that alias.
    expect(modelIconSlug("console-9b")).toBeNull();
    expect(modelIconSlug("solar-pro")).toBeNull();
  });

  it("resolves the other vendors a gateway publishes", () => {
    expect(modelIconSlug("whisper-large-v3-turbo")).toBe("simple-icons:openai");
    expect(modelIconSlug("text-embedding-3-small")).toBe("simple-icons:openai");
    expect(modelIconSlug("anthropic-nemotron-3.5-lightning")).toBe("selfhst:nvidia");
    expect(modelIconSlug("selfhosted/parakeet-tdt-0.6b-v3")).toBe("selfhst:nvidia");
    expect(modelIconSlug("minimax/minimax-m2.7")).toBe("logos:minimax");
    expect(modelIconSlug("nova-3-multi")).toBe("simple-icons:deepgram");
    for (const id of ["KK-Fusion-1", "anthropic-KK-Fusion-1[1m]", "litellm/KK-Fusion-1"]) {
      expect(modelIconSlug(id)).toBe("fluent-emoji-flat:fire");
    }
  });

  it("returns null for an id no family matches", () => {
    expect(modelIconSlug("acme-sonnet")).toBe("logos:claude-icon");
    expect(modelIconSlug("acme-widget-9")).toBeNull();
  });
});

describe("AppIcon", () => {
  it("accepts only a prefix:name slug", () => {
    expect(isIconSlug("logos:claude-icon")).toBe(true);
    expect(isIconSlug("thesvg-color:zhipu")).toBe(true);
    expect(isIconSlug("claude")).toBe(false);
    expect(isIconSlug("logos:claude icon")).toBe(false);
    expect(isIconSlug("../logos:claude")).toBe(false);
    expect(isIconSlug(null)).toBe(false);
  });

  it("renders the key fallback for an invalid slug, and while the icon module loads", () => {
    const invalid = renderToStaticMarkup(<AppIcon slug="not a slug" />);
    expect(invalid).toContain('data-slot="app-icon-fallback"');
    expect(invalid).not.toContain('data-slot="app-icon"');
    // SSR never resolves the lazy module, so a valid slug renders the SAME
    // fallback at the same size: that is what keeps a row from shifting.
    const pending = renderToStaticMarkup(<AppIcon slug="logos:claude-icon" className="size-3.5" />);
    expect(pending).toContain('data-slot="app-icon-fallback"');
    expect(pending).toContain("size-3.5");
  });
});

describe("modelOptions", () => {
  it("returns the namespace once and label/keywords per id", () => {
    const { namespace, options } = modelOptions(GATEWAY);
    expect(namespace).toBe("anthropic-");
    expect(options.map((o) => o.id)).toEqual(GATEWAY);
    // The marked id reads as the plain model — the marker is wire syntax and
    // the row's own second line states the window.
    expect(options.map((o) => o.name)).toEqual([
      "deepseek-v4-pro",
      "fable-5-1",
      "gpt-6-astra",
      "opus-5",
      "qwen3.7-max",
    ]);
    // The folded-out namespace AND the marker must both stay searchable.
    expect(options[0]?.keywords).toEqual(["anthropic-deepseek-v4-pro[1m]"]);
    expect(renderToStaticMarkup(<>{options[0]?.icon}</>)).toContain('data-testid="model-mark"');
  });

  const STATS = [
    { id: "anthropic-opus", name: null, context_window: null, score: 20, output_cost: 25, speed: 50 },
    { id: "anthropic-gpt-6-astra", name: null, context_window: null, score: 64.8, output_cost: 0.4, speed: 150 },
    { id: "anthropic-fable", name: null, context_window: null, score: 42.4, output_cost: 3 },
    { id: "anthropic-unscored", name: null, context_window: null },
    "anthropic-bare",
  ];
  const ALL: ModelPickerPrefs = {
    sort: "catalog",
    direction: "desc",
    groupByProvider: true,
    badges: { score: true, cost: true, speed: true },
  };
  const ids = (rows: ReturnType<typeof modelRows>) => rows.flatMap((g) => g.options.map((o) => o.id));
  const markup = (option: ScoredModelOption | undefined) =>
    option?.badge ? renderToStaticMarkup(<>{option.badge}</>) : null;

  it("badges only rows with stats, each coloured against the list's own range", () => {
    const [group] = modelRows(modelOptions(STATS).options, ALL, "anthropic-");
    const rows = group!.options;
    expect(group!.heading).toBe("anthropic-");
    expect(markup(rows[0])).toMatch(/data-kind="score"[^>]*--score:0\.000[^>]*>20</);
    expect(markup(rows[1])).toMatch(/data-kind="score"[^>]*--score:1\.000[^>]*>65</);
    // Cost is inverted — the cheapest row is the green end — and formatted per magnitude.
    expect(markup(rows[1])).toMatch(/data-kind="cost"[^>]*--score:1\.000[^>]*>\$0\.4</);
    expect(markup(rows[0])).toMatch(/data-kind="cost"[^>]*--score:0\.000[^>]*>\$25</);
    expect(markup(rows[1])).toContain(">150 t/s<");
    // A shown stat this row lacks keeps an empty slot, so the speed column does not shift.
    expect(markup(rows[2])).toContain('data-testid="model-stat-gap" data-kind="speed"');
    expect([markup(rows[3]), markup(rows[4])]).toEqual([null, null]);
    expect(renderToStaticMarkup(<ModelRowBody model={rows[0]!} />)).toContain('data-testid="model-stats"');
  });

  it("hides the badges a reader switched off, and drops rows left with none", () => {
    const [group] = modelRows(modelOptions(STATS).options, { ...ALL, badges: { score: false, cost: false, speed: true } }, "");
    expect(markup(group!.options[0])).not.toContain('data-kind="score"');
    expect(markup(group!.options[0])).toContain('data-kind="speed"');
    expect(markup(group!.options[2])).toBeNull();
  });

  it("puts a lone value mid-ramp rather than dividing by zero", () => {
    const [group] = modelRows(modelOptions([{ id: "only", name: null, context_window: null, score: 50 }]).options, ALL, "");
    expect(markup(group!.options[0])).toContain("--score:0.500");
  });

  it.each([
    ["score", "desc", ["anthropic-gpt-6-astra", "anthropic-fable", "anthropic-opus"]],
    ["score", "asc", ["anthropic-opus", "anthropic-fable", "anthropic-gpt-6-astra"]],
    ["cost", "asc", ["anthropic-gpt-6-astra", "anthropic-fable", "anthropic-opus"]],
    ["cost", "desc", ["anthropic-opus", "anthropic-fable", "anthropic-gpt-6-astra"]],
    ["speed", "desc", ["anthropic-gpt-6-astra", "anthropic-opus", "anthropic-fable"]],
    ["speed", "asc", ["anthropic-opus", "anthropic-gpt-6-astra", "anthropic-fable"]],
  ] as const)("sorts by %s %s, rows without the stat last in catalog order", (sort, direction, first) => {
    const order = ids(modelRows(modelOptions(STATS).options, { ...ALL, sort, direction }, ""));
    expect(order.slice(0, 3)).toEqual(first);
    expect(order.slice(3)).toEqual(["anthropic-unscored", "anthropic-bare"]);
  });

  it("keeps catalog order whatever the direction", () => {
    const catalog = ids(modelRows(modelOptions(STATS).options, ALL, ""));
    expect(ids(modelRows(modelOptions(STATS).options, { ...ALL, direction: "asc" }, ""))).toEqual(catalog);
  });

  it.each([
    ["asc", ["Anthropic", "OpenAI", "Other"]],
    ["desc", ["OpenAI", "Anthropic", "Other"]],
  ] as const)("groups by provider alphabetically %s, catalog order inside, unknowns last as Other", (direction, headings) => {
    const rows = modelRows(
      modelOptions([...STATS, "fast-group", "anthropic-sonnet"]).options,
      { ...ALL, sort: "provider", direction },
      "x",
    );
    expect(rows.map((g) => g.heading)).toEqual(headings);
    expect(Object.fromEntries(rows.map((g) => [g.heading, g.options.map((o) => o.id)]))).toEqual({
      Anthropic: ["anthropic-opus", "anthropic-fable", "anthropic-sonnet"],
      OpenAI: ["anthropic-gpt-6-astra"],
      Other: ["anthropic-unscored", "anthropic-bare", "fast-group"],
    });
  });

  // OpenCode addresses every model as `provider/model`, so its catalog has one
  // namespace per provider rather than one for the whole list.
  const OPENCODE = [
    { id: "litellm/opus", name: null, context_window: null, score: 52 },
    { id: "litellm/fable", name: null, context_window: null, score: 62 },
    { id: "litellm/gpt-5.6-sol", name: "Sol", context_window: null },
    "opencode/big-pickle",
    { id: "openrouter/google/gemini-4", name: null, context_window: null, score: 55 },
    { id: "openrouter/anthropic/claude-opus-5.5", name: null, context_window: null, score: 60 },
  ];

  it("heads one group per provider by default and sorts within each provider", () => {
    const { namespace, options } = modelOptions(OPENCODE);
    expect(namespace).toBe("");
    const catalog = modelRows(options, ALL, undefined);
    expect(catalog.map((g) => [g.heading, g.options.map((o) => o.name)])).toEqual([
      ["litellm", ["Opus", "Fable", "Sol"]],
      // The same rule a bare alias gets everywhere: all letters, so capitalised.
      ["opencode", ["Big-Pickle"]],
      ["openrouter", ["google/gemini-4", "anthropic/claude-opus-5.5"]],
    ]);
    expect(ids(catalog)).toEqual(OPENCODE.map((entry) => (typeof entry === "string" ? entry : entry.id)));

    // Under a stat sort, provider sections stay intact and sorting applies inside each.
    const scored = modelRows(options, { ...ALL, sort: "score", direction: "desc" }, undefined);
    expect(scored.map((g) => [g.heading, g.options.map((o) => o.name)])).toEqual([
      ["litellm", ["Fable", "Opus", "Sol"]],
      ["opencode", ["Big-Pickle"]],
      ["openrouter", ["anthropic/claude-opus-5.5", "google/gemini-4"]],
    ]);
  });

  it("flattens a provider/model catalog with full names when groupByProvider is off", () => {
    const { options } = modelOptions(OPENCODE);
    const flatScore = modelRows(options, { ...ALL, sort: "score", groupByProvider: false }, undefined);
    expect(flatScore).toHaveLength(1);
    expect(flatScore[0]?.options.slice(0, 4).map((o) => o.name)).toEqual([
      "litellm/fable",
      "openrouter/anthropic/claude-opus-5.5",
      "openrouter/google/gemini-4",
      "litellm/opus",
    ]);

    const flatCatalog = modelRows(options, { ...ALL, groupByProvider: false }, undefined);
    expect(flatCatalog).toHaveLength(1);
    expect(flatCatalog[0]?.heading).toBeUndefined();
    expect(flatCatalog[0]?.options[0]?.name).toBe("litellm/opus");
  });

  it("does not section a catalog where any id lacks a provider", () => {
    const rows = modelRows(modelOptions(["litellm/opus", "sonnet"]).options, ALL, undefined);
    expect(rows.map((g) => g.heading)).toEqual([undefined]);
  });

  it("reads stored prefs defensively, falling back field by field", () => {
    expect(parseModelPickerPrefs(null)).toEqual(ALL);
    expect(parseModelPickerPrefs("not json")).toEqual(ALL);
    // A value the previous build wrote (`score-desc`) is no longer a sort, so it reads as the default.
    expect(parseModelPickerPrefs('{"sort":"score-desc","direction":"up","badges":{"cost":false}}')).toEqual({
      sort: "catalog",
      direction: "desc",
      groupByProvider: true,
      badges: { score: true, cost: false, speed: true },
    });
    expect(parseModelPickerPrefs('{"sort":"speed","direction":"asc","groupByProvider":false}')).toMatchObject({
      sort: "speed",
      direction: "asc",
      groupByProvider: false,
    });
  });

  it("leaves a Codex catalog whole", () => {
    const { namespace, options } = modelOptions(CODEX);
    expect(namespace).toBe("");
    expect(options.map((o) => o.name)).toEqual(CODEX);
  });

  it("prefers a declared name and still keeps the raw id searchable", () => {
    const { options } = modelOptions([
      { id: "anthropic-gpt-5.6-luna", name: "GPT-5.6 Luna", context_window: 353_400 },
      { id: "anthropic-opus-5", name: null, context_window: 1_000_000 },
    ]);
    // Declared wins; undeclared falls back to the id's own folded spelling —
    // never a guessed name.
    expect(options.map((o) => o.name)).toEqual(["GPT-5.6 Luna", "opus-5"]);
    // A reader who knows the provider's spelling must still find the renamed row.
    expect(options[0]?.keywords).toEqual(["anthropic-gpt-5.6-luna"]);
  });

  it("describes a published window and says NOTHING about an absent one", () => {
    const { options } = modelOptions([
      { id: "anthropic-opus-5", name: null, context_window: 1_000_000 },
      { id: "anthropic-glm-5.3", name: null, context_window: null },
    ]);
    expect(options[0]?.description).toBe("1M context window");
    // The central honesty rule: an unmeasured window is an ABSENT line, never
    // a row claiming zero context.
    expect(options[1]?.description).toBeUndefined();
  });

  it("takes bare ids too, because a live session's vocabulary is strings", () => {
    const { options } = modelOptions(["opus", "sonnet"]);
    expect(options.map((o) => o.name)).toEqual(["Opus", "Sonnet"]);
    expect(options.every((o) => o.description === undefined)).toBe(true);
  });

  // Effort is a per-AGENT launch setting with its own pill (`EffortPill`), not a
  // per-model option: the vendored row inside this selector keys off the
  // selected model, and "Agent default" selects none.
  it("never offers an effort control inside the model rows", () => {
    const { options } = modelOptions([
      { id: "anthropic-opus-5", name: "Opus 5", context_window: 1_000_000 },
    ]);
    expect(options.every((o) => o.efforts === undefined)).toBe(true);
  });
});

describe("enrichedCatalog", () => {
  const CATALOG = [
    { id: "anthropic-opus-5", name: "Opus 5", context_window: 1_000_000 },
    { id: "anthropic-sonnet-5", name: "Sonnet 5", context_window: 1_000_000 },
  ];

  it("keeps MEMBERSHIP with the ids and takes only display facts from the catalog", () => {
    // The live session can switch to `anthropic-opus-5` and to a model the
    // catalog has never heard of; it cannot switch to `anthropic-sonnet-5`.
    const entries = enrichedCatalog(["anthropic-opus-5", "anthropic-glm-5.3"], CATALOG);
    expect(entries.map((e) => (typeof e === "string" ? e : e.id))).toEqual([
      "anthropic-opus-5",
      "anthropic-glm-5.3",
    ]);
    const { options } = modelOptions(entries);
    expect(options[0]?.name).toBe("Opus 5");
    expect(options[0]?.description).toBe("1M context window");
    // An id the catalog never named keeps its own spelling (the namespace fold
    // is the only thing applied to it) and claims no window.
    expect(options[1]?.name).toBe("glm-5.3");
    expect(options[1]?.description).toBeUndefined();
  });

  it("passes the ids straight through when no catalog has loaded", () => {
    expect(enrichedCatalog(["opus", "sonnet"], undefined)).toEqual(["opus", "sonnet"]);
    expect(enrichedCatalog(["opus"], [])).toEqual(["opus"]);
  });
});

describe("the long-context marker", () => {
  it("is spelled identically in the engine and the client", () => {
    // Two literals, one meaning: `registry.py` decides WHICH id of a redundant
    // pair is offered, `adapters/model.ts` decides how that id READS. They are
    // too short to be worth a wire field and too coupled to drift silently —
    // if the engine started emitting `[1M]`, the label would stop stripping it
    // and every row would print the marker again with nothing failing.
    const engine = readFileSync(
      resolve(__dirname, "../../../src/grove/core/agents/registry.py"),
      "utf8",
    );
    const match = engine.match(/^CONTEXT_VARIANT_SUFFIX = "(.+)"$/m);
    expect(match?.[1], "registry.py must declare CONTEXT_VARIANT_SUFFIX").toBeDefined();

    const client = readFileSync(resolve(__dirname, "../../lib/grove/adapters/model.ts"), "utf8");
    expect(client).toContain(`const CONTEXT_VARIANT_SUFFIX = "${match?.[1]}";`);
  });

  it("is stripped from a label but never from the id", () => {
    // The row already states the window in words underneath, so printing the
    // marker is the same fact twice in a spelling nobody says out loud.
    const { options } = modelOptions([
      { id: "anthropic-opus-5[1m]", name: null, context_window: 1_000_000 },
      { id: "anthropic-glm-5.3", name: null, context_window: 892_928 },
    ]);
    expect(options[0]?.name).toBe("opus-5");
    // The id is what gets SENT and what a reader may search for, so it is
    // untouched on both counts.
    expect(options[0]?.id).toBe("anthropic-opus-5[1m]");
    expect(options[0]?.keywords).toEqual(["anthropic-opus-5[1m]"]);
  });

  it("does not disturb the namespace fold it now sits beside", () => {
    // Every remainder still starts with a letter, so the fold still fires —
    // the marker is a suffix and the guard reads the head.
    expect(
      modelNamespace(["anthropic-opus-5[1m]", "anthropic-glm-5.3", "anthropic-sonnet-5[1m]"]),
    ).toBe("anthropic-");
  });

  it("leaves a declared name alone, marker or not", () => {
    // A declared name is what the operator typed; stripping anything from it
    // would be the client editing their answer.
    const { options } = modelOptions([
      { id: "anthropic-opus-5[1m]", name: "Claude Opus 5", context_window: 1_000_000 },
    ]);
    expect(options[0]?.name).toBe("Claude Opus 5");
  });
});

describe("contextWindowLabel", () => {
  it("reads as scale, not precision", () => {
    expect(contextWindowLabel(1_000_000)).toBe("1M context window");
    expect(contextWindowLabel(1_100_000)).toBe("1.1M context window");
    expect(contextWindowLabel(1_048_576)).toBe("1M context window");
    expect(contextWindowLabel(353_400)).toBe("353.4K context window");
    expect(contextWindowLabel(131_072)).toBe("131.1K context window");
  });

  it("is null for every shape that is not a measurement", () => {
    // Each of these would otherwise render as a confident claim about a model
    // nobody measured.
    expect(contextWindowLabel(null)).toBeNull();
    expect(contextWindowLabel(undefined)).toBeNull();
    expect(contextWindowLabel(0)).toBeNull();
    expect(contextWindowLabel(-1)).toBeNull();
    expect(contextWindowLabel(Number.NaN)).toBeNull();
    expect(contextWindowLabel(Number.POSITIVE_INFINITY)).toBeNull();
  });
});
