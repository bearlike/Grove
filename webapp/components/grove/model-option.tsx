"use client";

import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { ArrowDownUpIcon, CircleDotIcon, CircleIcon, DiscIcon, OrbitIcon } from "lucide-react";
import { create } from "zustand";

import type { ModelOption } from "@/components/assistant-ui/model-selector";
import type { ModelOptionView } from "@/lib/grove/api/types";
import { AppIcon } from "@/components/grove/app-icon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  contextWindowLabel,
  isProviderCatalog,
  modelIconSlug,
  modelLabel,
  modelNamespace,
  modelProvider,
  modelTier,
  type ModelTier,
} from "@/lib/grove/adapters/model";

/**
 * One glyph per routing tier, an ordinal ladder the way the effort marks are:
 * a dot, a filled dot, a disc, an orbit — more mass, bigger class. A tier
 * proxies across vendors, so a brand mark would claim a provenance the id
 * does not carry; the theme colours the ladder by `data-tier`.
 */
const TIER_ICON: Readonly<Record<ModelTier, LucideIcon>> = {
  small: CircleIcon,
  medium: CircleDotIcon,
  large: DiscIcon,
  xlarge: OrbitIcon,
};

/** The mark for one model id: its tier glyph, its brand, or a key when neither is known. */
export function ModelMark({
  id,
  className,
}: {
  readonly id: string;
  readonly className?: string;
}): ReactNode {
  const tier = modelTier(id);
  if (tier) {
    const Icon = TIER_ICON[tier];
    return <Icon aria-hidden className={className} data-testid="model-mark" data-tier={tier} />;
  }
  return <AppIcon slug={modelIconSlug(id)} className={className} data-testid="model-mark" />;
}

/**
 * A catalog entry as the pickers take it: an enriched row, or a bare id.
 *
 * Both shapes are real and neither is a legacy of the other. `GET /models`
 * answers enriched rows for a create surface, while a LIVE session's switch
 * vocabulary is `SessionControlsView.models` — a tuple of strings the agent
 * itself reported, which no catalog endpoint can name or measure.
 */
export type ModelCatalogEntry = ModelOptionView | string;

function entryId(entry: ModelCatalogEntry): string {
  return typeof entry === "string" ? entry : entry.id;
}

/**
 * Enrich a list of bare ids with whatever the catalog knows about each.
 *
 * For a surface whose MEMBERSHIP comes from somewhere the catalog cannot
 * override — the live session's own `--model` vocabulary — while the display
 * facts still come from `GET /models`. The ids decide which rows exist; the
 * catalog decides only what they are called and how much they hold, and an id
 * the catalog has never heard of keeps its own spelling with no window.
 *
 * Joining rather than substituting is what keeps the two honest if they ever
 * disagree: a model the agent can switch to still appears, named or not.
 */
export function enrichedCatalog(
  ids: readonly string[],
  catalog: readonly ModelOptionView[] | undefined,
): readonly ModelCatalogEntry[] {
  if (!catalog?.length) return ids;
  const known = new Map(catalog.map((option) => [option.id, option]));
  return ids.map((id) => known.get(id) ?? id);
}

/**
 * One catalog, read the way every picker shows it.
 *
 * The three model controls used to each decide their own label, mark and
 * search terms; this is the single place a catalog becomes rows. The shared
 * namespace comes back beside the rows so the caller can print it once as a
 * heading rather than per row. Ids are the vendored `ModelOption` ids
 * verbatim — the label is display only, and `keywords` keeps the full id
 * searchable after the namespace has been folded out of the visible text.
 *
 * **Precedence on the name is declared-over-derived, and the fallback is the
 * point.** A canonical name is what an operator SAID this model is called, so
 * it wins; with none, `modelLabel` spells the id the way it always has. That
 * is what lets one component serve a gateway catalog nobody has named yet and
 * a fully named one, with no mode and no second component.
 *
 * `description` carries the context window and is simply absent when no source
 * published one — the vendored row renders a name-only item for those, so an
 * unmeasured model is a shorter row rather than a row claiming zero.
 */
export function modelOptions(catalog: readonly ModelCatalogEntry[]): {
  readonly namespace: string;
  readonly options: readonly ScoredModelOption[];
} {
  const ids = catalog.map(entryId);
  // A `provider/model` catalog has one namespace per provider, so none is folded
  // here: `modelRows` heads a group per provider and folds it there instead.
  const sectioned = isProviderCatalog(ids);
  const namespace = sectioned ? "" : modelNamespace(ids);
  return {
    namespace,
    options: catalog.map((entry) => {
      const id = entryId(entry);
      const declared = typeof entry === "string" ? null : entry.name;
      const window = typeof entry === "string" ? null : contextWindowLabel(entry.context_window);
      const stats: Partial<Record<ModelStat, number>> = {};
      if (typeof entry !== "string") {
        if (entry.score != null) stats.score = entry.score;
        if (entry.output_cost != null) stats.cost = entry.output_cost;
        if (entry.speed != null) stats.speed = entry.speed;
      }
      return {
        id,
        name: declared ?? modelLabel(id, namespace),
        icon: <ModelMark id={id} />,
        // The full id stays searchable whatever the row is called: a reader who
        // knows the provider's spelling must still find the row that now shows
        // a canonical name, and the namespace fold has hidden part of it too.
        keywords: [id],
        ...(window ? { description: window } : {}),
        stats,
        provider: modelProvider(id),
        ...(sectioned ? { section: id.slice(0, id.indexOf("/")) } : {}),
      };
    }),
  };
}

/** The operator-declared figures a picker row can badge, sort and hide. */
export type ModelStat = "score" | "cost" | "speed";
export const MODEL_STATS: readonly ModelStat[] = ["score", "cost", "speed"];
export const MODEL_STAT_LABEL: Readonly<Record<ModelStat, string>> = {
  score: "Score",
  cost: "Output cost",
  speed: "Speed",
};

/** What the list is ordered by. The direction is a second, separate choice. */
export const MODEL_SORTS = {
  catalog: "Catalog order",
  score: "Score",
  cost: "Output cost",
  speed: "Speed",
  provider: "Provider",
} as const;
export type ModelSort = keyof typeof MODEL_SORTS;

/** Applies to every sort but the catalog's own order; a provider sort reads it as Z→A / A→Z. */
export const MODEL_SORT_DIRECTIONS = { desc: "Descending", asc: "Ascending" } as const;
export type ModelSortDirection = keyof typeof MODEL_SORT_DIRECTIONS;

/** A picker row: the vendored option plus its declared stats, vendor, and the badges drawn from them. */
export type ScoredModelOption = ModelOption & {
  readonly stats?: Partial<Record<ModelStat, number>>;
  readonly provider?: string | null;
  /** The provider an id is addressed through (`litellm` in `litellm/opus`), set only for a `provider/model` catalog. */
  readonly section?: string;
  readonly badge?: ReactNode;
};

export type ModelPickerPrefs = {
  readonly sort: ModelSort;
  readonly direction: ModelSortDirection;
  /** Group a `provider/model` catalog (OpenCode) into one section per provider, sorting inside each. */
  readonly groupByProvider: boolean;
  readonly badges: Readonly<Record<ModelStat, boolean>>;
};

const PREFS_STORAGE_KEY = "grove.model-picker";
const DEFAULT_PREFS: ModelPickerPrefs = {
  sort: "catalog",
  // Highest first: the usual reason to sort a model list is to find the top of it.
  direction: "desc",
  groupByProvider: true,
  badges: { score: true, cost: true, speed: true },
};

/** Stored prefs, or the defaults for anything missing or malformed — storage is another tab's old write. */
export function parseModelPickerPrefs(raw: string | null): ModelPickerPrefs {
  try {
    const value: unknown = JSON.parse(raw ?? "null");
    if (typeof value !== "object" || value === null) return DEFAULT_PREFS;
    const { sort, direction, groupByProvider, badges } = value as {
      sort?: unknown;
      direction?: unknown;
      groupByProvider?: unknown;
      badges?: unknown;
    };
    const shown = typeof badges === "object" && badges !== null ? (badges as Record<string, unknown>) : {};
    return {
      sort: typeof sort === "string" && sort in MODEL_SORTS ? (sort as ModelSort) : DEFAULT_PREFS.sort,
      direction: direction === "asc" || direction === "desc" ? direction : DEFAULT_PREFS.direction,
      groupByProvider: groupByProvider !== false,
      badges: {
        score: shown.score !== false,
        cost: shown.cost !== false,
        speed: shown.speed !== false,
      },
    };
  } catch {
    return DEFAULT_PREFS;
  }
}

/**
 * How every model picker sorts and which badges it shows, remembered in `localStorage`.
 * Read at module load rather than in an effect: the pickers render only inside an opened
 * popover, never in server HTML, so there is no first paint for the stored value to disagree with.
 */
export const useModelPickerPrefs = create<
  ModelPickerPrefs & {
    setSort: (sort: ModelSort) => void;
    setDirection: (direction: ModelSortDirection) => void;
    setGroupByProvider: (groupByProvider: boolean) => void;
    setBadge: (stat: ModelStat, shown: boolean) => void;
  }
>((set, get) => {
  const save = (change: Partial<ModelPickerPrefs>): void => {
    set(change);
    const { sort, direction, groupByProvider, badges } = get();
    window.localStorage.setItem(
      PREFS_STORAGE_KEY,
      JSON.stringify({ sort, direction, groupByProvider, badges }),
    );
  };
  return {
    ...(typeof window === "undefined"
      ? DEFAULT_PREFS
      : parseModelPickerPrefs(window.localStorage.getItem(PREFS_STORAGE_KEY))),
    setSort: (sort) => save({ sort }),
    setDirection: (direction) => save({ direction }),
    setGroupByProvider: (groupByProvider) => save({ groupByProvider }),
    setBadge: (stat, shown) => save({ badges: { ...get().badges, [stat]: shown } }),
  };
});

/**
 * Where a value sits in this list's own range, 0 worst → 1 best. Benchmark scores bunch
 * mid-scale, so an absolute scale would paint every row one colour. Cost is inverted
 * (cheap is good) and read on a log scale, because prices span two orders of magnitude.
 */
function statLevel(stat: ModelStat, value: number, values: readonly number[]): number {
  const scale = stat === "cost" ? (v: number) => Math.log1p(v) : (v: number) => v;
  const low = Math.min(...values.map(scale));
  const high = Math.max(...values.map(scale));
  if (high <= low) return 0.5;
  const level = (scale(value) - low) / (high - low);
  return stat === "cost" ? 1 - level : level;
}

function statText(stat: ModelStat, value: number): string {
  if (stat === "score") return String(Math.round(value));
  if (stat === "cost") return `$${value < 10 ? Number(value.toFixed(1)) : Math.round(value)}`;
  return `${Math.round(value)} t/s`;
}

const STAT_TITLE: Readonly<Record<ModelStat, (value: number) => string>> = {
  score: (v) => `Score ${v}`,
  cost: (v) => `Output: $${v} per million tokens`,
  speed: (v) => `Output speed: ${v} tokens per second`,
};

/** One stat badge, filled along the red → yellow → green ramp by `--score` (0–1). */
export function ModelStatBadge({
  stat,
  value,
  level,
}: {
  readonly stat: ModelStat;
  readonly value: number;
  readonly level: number;
}): ReactNode {
  return (
    <Badge
      variant="ghost"
      data-testid="model-stat"
      data-kind={stat}
      title={STAT_TITLE[stat](value)}
      style={{ ["--score" as string]: level.toFixed(3) }}
    >
      {statText(stat, value)}
    </Badge>
  );
}

function sortOptions(
  items: readonly ScoredModelOption[],
  sort: ModelSort,
  direction: ModelSortDirection,
): ScoredModelOption[] {
  if (sort === "catalog") return [...items];
  const sign = direction === "asc" ? 1 : -1;
  if (sort === "provider") {
    return [...items].sort((a, b) => {
      const va = a.provider ?? OTHER_PROVIDER;
      const vb = b.provider ?? OTHER_PROVIDER;
      if (va === vb) return 0;
      return va === OTHER_PROVIDER || vb === OTHER_PROVIDER
        ? Number(va === OTHER_PROVIDER) - Number(vb === OTHER_PROVIDER)
        : sign * va.localeCompare(vb);
    });
  }
  const known = items.filter((o) => o.stats?.[sort] != null);
  const unknown = items.filter((o) => o.stats?.[sort] == null);
  known.sort((a, b) => sign * (a.stats![sort]! - b.stats![sort]!));
  return [...known, ...unknown];
}

/**
 * The rows every picker draws, badged and in the chosen order, as headed groups.
 *
 * A stat sort puts rows without that stat last, in catalog order, whichever the
 * direction, rather than guessing a value for them. A `provider/model` catalog
 * (OpenCode) heads one group per provider by default (`groupByProvider`) and
 * applies the chosen sort inside each group, folding the provider prefix out of
 * each row's name; unchecking it flattens all providers into one list with full
 * names. Outside a provider catalog (or when ungrouped), a provider sort heads
 * one group per vendor in the chosen direction with unknowns last, and every
 * other order is one group under `heading`. A shown stat that some rows lack
 * leaves an empty slot on those rows, so each badge kind stays one column.
 */
export function modelRows(
  options: readonly ScoredModelOption[],
  prefs: ModelPickerPrefs,
  heading: string | undefined,
): readonly { readonly heading: string | undefined; readonly options: readonly ScoredModelOption[] }[] {
  const shown = MODEL_STATS.filter(
    (stat) => prefs.badges[stat] && options.some((option) => option.stats?.[stat] != null),
  );
  const values = Object.fromEntries(
    shown.map((stat) => [stat, options.flatMap((o) => (o.stats?.[stat] == null ? [] : [o.stats[stat]]))]),
  ) as Record<ModelStat, number[]>;
  const badged = options.map((option) => {
    if (!shown.some((stat) => option.stats?.[stat] != null)) return option;
    const badge = (
      <span className="flex shrink-0 items-center gap-1" data-testid="model-stats">
        {shown.map((stat) => {
          const value = option.stats?.[stat];
          return value == null ? (
            <span key={stat} data-testid="model-stat-gap" data-kind={stat} />
          ) : (
            <ModelStatBadge key={stat} stat={stat} value={value} level={statLevel(stat, value, values[stat])} />
          );
        })}
      </span>
    );
    return { ...option, badge };
  });

  if (prefs.groupByProvider && badged.some((option) => option.section)) {
    // One group per provider in first-appearance order, sorted within each. The
    // heading carries the provider, so a row that still prints its id drops it.
    const sections = new Map<string | undefined, ScoredModelOption[]>();
    for (const option of badged) {
      const prefix = `${option.section}/`;
      const row = option.section && option.name.startsWith(prefix)
        ? { ...option, name: modelLabel(option.name.slice(prefix.length)) }
        : option;
      sections.set(option.section, [...(sections.get(option.section) ?? []), row]);
    }
    return [...sections].map(([section, members]) => ({
      heading: section,
      options: sortOptions(members, prefs.sort, prefs.direction),
    }));
  }
  const sign = prefs.direction === "asc" ? 1 : -1;
  if (prefs.sort === "provider") {
    const groups = new Map<string, ScoredModelOption[]>();
    for (const option of badged) {
      const vendor = option.provider ?? OTHER_PROVIDER;
      groups.set(vendor, [...(groups.get(vendor) ?? []), option]);
    }
    return [...groups]
      .sort(([a], [b]) =>
        a === OTHER_PROVIDER || b === OTHER_PROVIDER
          ? Number(a === OTHER_PROVIDER) - Number(b === OTHER_PROVIDER)
          : sign * a.localeCompare(b),
      )
      .map(([vendor, members]) => ({ heading: vendor, options: members }));
  }
  return [{ heading, options: sortOptions(badged, prefs.sort, prefs.direction) }];
}

const OTHER_PROVIDER = "Other";

/**
 * The sort and badge controls beside a picker's search field. A dropdown of its
 * own because the list below it is the picker's selection surface, and choosing
 * an order must not choose a model. No choice closes it: property, direction,
 * grouping and badges are set together in one visit, and the list re-orders
 * behind it as proof.
 */
export function ModelPickerMenu({
  hasProviders = false,
}: {
  /** Whether this catalog has `provider/model` sections (OpenCode) to group by. */
  readonly hasProviders?: boolean;
} = {}): ReactNode {
  const { sort, direction, groupByProvider, badges, setSort, setDirection, setGroupByProvider, setBadge } =
    useModelPickerPrefs();
  const keepOpen = (event: Event): void => event.preventDefault();
  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-xs"
          className="me-2 shrink-0"
          aria-label="Sort and badges"
          title="Sort and badges"
          data-testid="model-picker-menu"
        >
          <ArrowDownUpIcon />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <DropdownMenuSub>
          <DropdownMenuSubTrigger>
            <span className="flex min-w-0 flex-col">
              <span>Sort by</span>
              <span className="text-muted-foreground truncate text-xs">{MODEL_SORTS[sort]}</span>
            </span>
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="w-44">
            <DropdownMenuRadioGroup value={sort} onValueChange={(value) => setSort(value as ModelSort)}>
              {(Object.keys(MODEL_SORTS) as ModelSort[]).map((key) => (
                <DropdownMenuRadioItem key={key} value={key} onSelect={keepOpen}>
                  {MODEL_SORTS[key]}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        <DropdownMenuSub>
          {/* The catalog's own order has no direction, so the choice is parked, not hidden. */}
          <DropdownMenuSubTrigger disabled={sort === "catalog"}>
            <span className="flex min-w-0 flex-col">
              <span>Order</span>
              <span className="text-muted-foreground truncate text-xs">
                {sort === "catalog" ? "As listed" : MODEL_SORT_DIRECTIONS[direction]}
              </span>
            </span>
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent className="w-44">
            <DropdownMenuRadioGroup
              value={direction}
              onValueChange={(value) => setDirection(value as ModelSortDirection)}
            >
              {(Object.keys(MODEL_SORT_DIRECTIONS) as ModelSortDirection[]).map((key) => (
                <DropdownMenuRadioItem key={key} value={key} onSelect={keepOpen}>
                  {MODEL_SORT_DIRECTIONS[key]}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuSubContent>
        </DropdownMenuSub>
        {hasProviders ? (
          <DropdownMenuCheckboxItem
            checked={groupByProvider}
            onCheckedChange={(checked) => setGroupByProvider(checked === true)}
            onSelect={keepOpen}
          >
            Group by provider
          </DropdownMenuCheckboxItem>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Show badges</DropdownMenuLabel>
        {MODEL_STATS.map((stat) => (
          <DropdownMenuCheckboxItem
            key={stat}
            checked={badges[stat]}
            onCheckedChange={(checked) => setBadge(stat, checked === true)}
            onSelect={keepOpen}
          >
            {MODEL_STAT_LABEL[stat]}
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * The vendored row's own anatomy plus trailing badges, passed as the item's
 * `children` only when there are badges — a row without any stays the vendored
 * default, so the registry-locked component is never edited.
 */
export function ModelRowBody({ model }: { readonly model: ScoredModelOption }): ReactNode {
  return (
    <>
      {model.icon && (
        <span className="mt-[3px] flex size-3.5 shrink-0 items-center justify-center [&_svg]:size-3.5">
          {model.icon}
        </span>
      )}
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate font-medium">{model.name}</span>
        {model.description && <span className="text-muted-foreground truncate text-xs">{model.description}</span>}
      </span>
      {model.badge}
    </>
  );
}
