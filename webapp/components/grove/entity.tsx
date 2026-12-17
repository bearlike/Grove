import { FolderGit2Icon, GitBranchIcon, MapPinIcon, MonitorIcon, ServerIcon } from "lucide-react";

import { LoopingText } from "@/components/grove/overflow-text";
import { nodeTone } from "@/lib/grove/adapters/nodes";
import { cn } from "@/lib/utils";

/**
 * The entity vocabulary: one glyph per KIND of thing Grove names.
 *
 * WHY THIS EXISTS. A workspace subtitle used to read `Grove · main` — a project
 * and a branch in identical weight, colour and treatment, separated by a
 * middot. Nothing on that line was visually typed, so the reader had to infer
 * from POSITION that the first token was a project and the second a branch.
 * The middot was load-bearing punctuation standing in for the type information
 * the line never carried.
 *
 * A leading glyph makes the line parseable at a glance instead of read left to
 * right, and it makes the middot unnecessary: two typed entities need no
 * separator, because the glyph already says where one ends and the next begins.
 *
 * THE RULE: a project, a branch or a location reads the SAME WAY everywhere it
 * appears — the rail, a fleet card, a table cell, a header. That is the whole
 * point of putting it here rather than composing an icon beside a string at
 * each call site, and it is why these take no `icon` prop: a caller that can
 * choose the glyph is a caller that can disagree with every other caller.
 *
 * Icons are `aria-hidden` and the kind is restated in `sr-only` text. A screen
 * reader announcing "folder git 2 Grove" is worse than useless, but a reader
 * that hears only "Grove" has lost exactly the typing the glyph adds for
 * everyone else — so the type is spoken as a word rather than drawn.
 *
 * THE GLYPH IS SIZED IN `em`, NOT IN PIXELS. "Reads the same way everywhere"
 * has to mean the same PROPORTION, not the same absolute size: these labels sit
 * on a `text-sm` fleet card and on a `text-xs` subtitle in a 260px rail, and a
 * fixed 14px mark that looks right on the first is a heavy smudge on the
 * second — two of them on one 12px line is the "visual noise" this vocabulary
 * exists to avoid. At `1em` the mark tracks whatever type size the call site
 * already set, so no caller ever needs to override it, which is the property
 * that keeps the vocabulary from being negotiated per surface.
 */

/** Shared anatomy. Not exported: a caller picking its own glyph defeats the vocabulary. */
function EntityLabel({
  kind,
  value,
  Icon,
  mono,
  tone,
  spokenKind = kind,
  className = "",
}: {
  kind: string;
  value: string;
  Icon: React.ComponentType<React.SVGProps<SVGSVGElement>>;
  mono: boolean;
  /** An identity colour for the glyph and the name together. Absent, both keep their neutral tiers. */
  tone?: string;
  /** Word spoken to assistive tech and shown on hover; defaults to `kind`. */
  spokenKind?: string;
  className?: string;
}): React.ReactNode {
  return (
    // `min-w-0` on the row and `truncate` on the text: the glyph must never be
    // the thing that shrinks. A clipped branch name is legible; a clipped icon
    // is a smudge, and it is the part carrying the type.
    //
    // `cn`, not a template literal: tailwind-merge is what lets a caller's
    // `text-xs` actually replace an inherited size instead of both classes
    // landing and the winner being decided by stylesheet order.
    <span
      className={cn("inline-flex min-w-0 items-center gap-1", className)}
      title={`${spokenKind}: ${value}`}
      // Inline, so it outranks a caller's text tier: the colour is the node's, not the surface's.
      style={tone ? { color: tone } : undefined}
      data-testid={`entity-${kind.toLowerCase()}`}
    >
      <Icon aria-hidden className={cn("size-[1em] shrink-0", !tone && "text-muted-foreground")} />
      <span className="sr-only">{spokenKind}: </span>
      {/* `LoopingText` rather than a bare `truncate`: inside a
          `ScannedTextScope` — the sidebar, and only the sidebar — an
          overflowing name loops instead of clipping, and everywhere else it
          renders exactly the clipped line it always did. Putting the seam here
          rather than a `marquee` prop on each label is what stops two callers
          disagreeing about it, the same argument that keeps `icon` off these
          components. */}
      <LoopingText className={cn(mono && "font-mono")}>{value}</LoopingText>
    </span>
  );
}

/**
 * The marks §7 of the design system fixes per entity, exported so a surface
 * whose GEOMETRY forbids `EntityLabel`'s anatomy still cannot choose a
 * different glyph.
 *
 * The rail's session row is that surface: its metadata sits on a fixed 16px
 * line with fixed 12px icons in equal grid tracks, where these labels size
 * their mark in `em` and let it grow with the type. One mark per entity is the
 * rule; `EntityLabel` is only its most common carrier.
 */
export const PROJECT_GLYPH = FolderGit2Icon;
export const BRANCH_GLYPH = GitBranchIcon;
export const HOST_GLYPH = MonitorIcon;
export const NODE_GLYPH = ServerIcon;

/**
 * The floor a project name keeps before a branch sharing its row may crowd it
 * out.
 *
 * WHY THIS EXISTS. Two flex items with the default shrink algorithm split a
 * deficit proportional to each item's own basis, so the LARGER item is
 * shrunk by the LARGER absolute amount. A project name is routinely the
 * longer string of the pair (a repo name) beside a short branch (`main`) —
 * so without a floor, the project was the one that shrank away first, which
 * is backwards: it is the thing a reader identifies the row BY, and the
 * branch is secondary.
 *
 * WHY `calc(1em + 0.25rem + 8ch)` AND NOT JUST `8ch`. `ch` sizes the
 * guarantee to the readable NAME text, but `ProjectLabel` is icon-plus-text —
 * the icon is `size-[1em]` and sits a `gap-1` (`0.25rem`) from the string —
 * so an `8ch` floor on the whole element would let the icon and its gap eat
 * into the 8 characters it promises. Adding both back is what makes the
 * floor land on the text itself.
 *
 * WHY A MINIMUM AND NOT A FIXED WIDTH. A fixed cap (`max-w-*`) would clip the
 * project name even where the row has room to spare — the mobile sheet
 * renders this same row at close to the full viewport width, and there the
 * project name should show in FULL, with the branch beside it. A `min-width`
 * only ever binds when space is actually short: flexbox stops shrinking the
 * project at this floor and redirects the remaining deficit onto the
 * sibling that still has room, which is `BranchLabel` — it carries none of
 * its own. One rule, both widths.
 */
export const PROJECT_MIN_WIDTH = "min-w-[calc(1em_+_0.25rem_+_8ch)]";

/** A repository. `FolderGit2Icon` rather than a bare folder: a Grove project is always a git repo. */
export function ProjectLabel({
  name,
  className,
}: {
  name: string;
  className?: string;
}): React.ReactNode {
  return <EntityLabel kind="Project" value={name} Icon={FolderGit2Icon} mono={false} className={className} />;
}

/**
 * A machine in the fleet: this host (the hub, `MonitorIcon`) or a remote node
 * (`ServerIcon`). Distinct silhouettes make it obvious at a glance which groups
 * live on this machine and which live outside it.
 *
 * The one entity that carries a colour: several nodes hold the same project,
 * so each machine keeps one identity colour (`nodeTone`) on its glyph and name.
 */
export function NodeLabel({
  name,
  host = false,
  className,
}: {
  name: string;
  /** True when this is the local host (the hub) rather than a remote node. */
  host?: boolean;
  className?: string;
}): React.ReactNode {
  return (
    <EntityLabel
      kind="Node"
      spokenKind={host ? "Host" : "Remote node"}
      value={name}
      Icon={host ? HOST_GLYPH : NODE_GLYPH}
      mono={false}
      tone={nodeTone(name)}
      className={className}
    />
  );
}

/** A git branch. Mono, because a branch name is an identifier the user may have to retype. */
export function BranchLabel({
  name,
  className,
}: {
  name: string;
  className?: string;
}): React.ReactNode {
  return <EntityLabel kind="Branch" value={name} Icon={GitBranchIcon} mono className={className} />;
}

/**
 * A directory on disk — the coordinate a session ran in.
 *
 * Distinct from `ProjectLabel` on purpose: a session's `cwd` is frequently NOT
 * a repo root, and the catalog carries rows whose enclosing project is `None`.
 * Drawing a repo mark over a bare path would assert something the data does not.
 */
export function LocationLabel({
  path,
  className,
}: {
  path: string;
  className?: string;
}): React.ReactNode {
  return <EntityLabel kind="Location" value={path} Icon={MapPinIcon} mono className={className} />;
}
