"use client";

import { TicketIcon, TriangleAlertIcon } from "lucide-react";

import { CardScroll, PanelSection } from "@/components/grove/card";
import { PhaseBadge } from "@/components/grove/fleet/badges";
import { phaseLabel } from "@/components/grove/fleet/tokens";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import type { PhaseView, RepoRef, TicketProviderView, TicketRef } from "@/lib/grove/api";
import { ticketKey, useTicketProviders, useTickets } from "@/lib/grove/hooks";
import { cn } from "@/lib/utils";
import { TicketProgressMeter } from "./phase-meter";
import {
  compareTicketRefs,
  mergeTicket,
  providerLabel,
  ticketGlyph,
  ticketIdLabel,
  ticketKindLabel,
  ticketPhaseKey,
  ticketPhases,
  ticketRollup,
  ticketState,
  ticketStateColour,
  ticketStateLabel,
  titleRuns,
  type PanelTab,
  type TicketPhaseMark,
} from "./selectors";

/**
 * Past this many rows the list bounds itself and scrolls, rather than making a
 * card taller than the pane it lives in. A VISIBLE count sits in the header, so
 * a bound is never a silent cap (§10) — every row stays in the DOM, reachable by
 * keyboard and by find-in-page.
 */
const BOUNDED_ROWS = 6;

/**
 * The issues and pull requests this workspace is working — the tracker's view of
 * the job, beside the agent's.
 *
 * WHY THIS IS A CARD AND NOT A ROW OF CHIPS. The linkage used to render as
 * `#123` badges inside a "Links" card that was mounted only when
 * `ticket_refs` was non-empty — so a workspace with no ticket showed NOTHING:
 * not the card, not an explanation, not the command that would attach one. The
 * two most common states of this data (empty, and "one issue whose title you
 * want to read") were the two it served worst. The card is now unconditional and
 * every state below is a state a reader can act on.
 *
 * Mounts on an issue ALONE. An orchestrator attaches the issue at create and
 * the PR appears near the end, so requiring both would blank the linkage for
 * most of a workspace's life.
 *
 * PROVIDER-NEUTRAL BY CONSTRUCTION: nothing here knows what a Gitea is. Every
 * tracker-specific string comes from the wire (`provider`, `status`, `url`) or
 * from a `Record` over the wire enum in `selectors.ts`, so a fourth provider is
 * a row in that table and no change here.
 *
 * TWO CLAIMS PER ROW, AND THE POINT IS THAT THEY CAN DISAGREE. The tracker says
 * what the ticket IS (`open`, `merged`) and the agent says how far GROVE has got
 * on it — an issue that still reads `open` while Grove reports `deliver` is
 * the ordinary shape of a task in flight, and a reader who can only see one half
 * cannot tell that from a workspace that has stalled. `phase` is threaded in
 * rather than fetched: the Info tab already holds both halves, so the join is a
 * pure `Map` lookup and this card gains no request, no hook and no failure mode.
 */
export function TicketRefsCard({
  repo,
  refs,
  phase,
  onNavigate,
}: {
  repo: RepoRef | null;
  refs: readonly TicketRef[];
  phase: PhaseView | null;
  onNavigate?: (tab: PanelTab) => void;
}) {
  // `null` means DO NOT RESOLVE, and it is what the public share view passes.
  // Two reasons, and the first is not about tidiness: resolving a ticket needs
  // the host's own tracker credential, so doing it for an unauthenticated
  // reader would let an anonymous request drive an authenticated outbound call
  // and put a private tracker's prose on a public page. The second is that a
  // repo address is a host path, which that payload deliberately does not carry.
  // Both hooks already gate on `repo !== null`, so this costs no request.
  const providers = useTicketProviders(repo);
  const configured = configuredProviders(providers.data);
  const live = useTickets(repo, refs, configured);
  const claims = ticketPhases(phase);
  // A DISABLED query is pending forever (see `useTickets`' own note on why it
  // reads `isLoading` rather than `isPending`), so without this the rows would
  // report "resolving" for the life of the page on a surface that is never
  // going to resolve anything. Not resolving and not-yet-resolved are different
  // states and only one of them ever ends.
  const resolving = repo !== null;

  // The stored refs are the spine and the live reads are enrichment over them:
  // rows exist, in order, before any request resolves.
  //
  // `providers.isPending` counts as resolving. Nothing can be asked until the
  // provider list lands, and the first paint that treated "not asked yet" as
  // "answered nothing" said `No title recorded` about a ticket whose title
  // arrived 200ms later — an unknown rendered as a fact.
  const rows = refs.map((ref) => ({
    // The STORED coordinate, not the merged one: a resolve may correct `kind`
    // (a forge numbers issues and pull requests in one space, so a ref attached
    // as an issue can come back a PR), and keying a row on a value the server
    // can change is how two rows collide on one React key.
    key: ticketKey(ref),
    ticket: mergeTicket(ref, live.byKey.get(ticketKey(ref))),
    // Keyed off the STORED coordinate for the same reason `key` is, and one
    // more: `ticketPhaseKey` omits `kind` entirely, so the claim stays attached
    // even across the correction that would move a three-part key.
    //
    // `?? null` is the whole "not reported" state. A ticket the agent has not
    // claimed gets no mark — never `scope`, never an unfilled step zero —
    // which is exactly how the fleet already draws a workspace that has
    // reported nothing.
    phase: claims.get(ticketPhaseKey(ref)) ?? null,
    resolving:
      resolving &&
      (providers.isPending || live.loading) &&
      !live.byKey.has(ticketKey(ref)),
  }));
  rows.sort((a, b) => compareTicketRefs(a.ticket, a.phase, b.ticket, b.phase));

  // Only claimable once the provider list has actually ANSWERED. Computed off
  // `providers.data ?? []` while it was loading, this note accused every
  // provider on the card — including the configured one — of having no
  // credentials, for the whole first paint. A check that has not run yet has no
  // verdict to report.
  const unresolvable = providers.isSuccess
    ? [...new Set(refs.map((ref) => ref.provider))].filter(
        (provider) => !configured.includes(provider),
      )
    : [];

  if (rows.length === 0) {
    return (
      <TicketsEmpty
        providers={providers.data}
        failed={providers.isError}
        onNavigate={onNavigate}
      />
    );
  }

  // Both halves of this are already on the page, so the aggregate costs no
  // request — and it belongs HERE rather than on the Task card because it is an
  // aggregate over these rows. The Task card reports the workspace's own claim,
  // which is a different object and must never be averaged with them.
  const rollup = ticketRollup(refs, phase);

  return (
    <PanelSection
      icon={<TicketIcon />}
      title="Tickets"
      summary={<span data-testid="ticket-count">{refs.length} linked</span>}
      flush
      data-testid="tickets-card"
    >
      {/* One child, because a `flush` card's body still spaces its rows: the
          list and its notes are one stack separated by rules, not by gutters. */}
      <div className="@container/tickets flex min-w-0 flex-col">
        {rollup && (
          <div className="border-b border-border p-3">
            <TicketProgressMeter rollup={rollup} />
          </div>
        )}
        {/* BOUNDED, NOT CAPPED: past a handful of rows the list scrolls inside
            the card instead of making the card the page, and every row is still
            rendered. The header's `N linked` is what stops the bound reading as
            a silent truncation. */}
        <Bounded rows={rows.length}>
          <ul className="divide-y divide-border" data-testid="ticket-refs">
            {rows.map(({ key, ticket, resolving, phase: claim }) => (
              <li key={key}>
                <TicketRow
                  ticket={ticket}
                  resolving={resolving}
                  phase={claim}
                />
              </li>
            ))}
          </ul>
        </Bounded>

        {rows.some(({ ticket }) => ticket.ambiguous) && (
          <Note data-testid="tickets-ambiguous-note">
            A link marked{" "}
            <span className="text-content-secondary">uncertain</span> was
            inferred from this branch, and more than one ticket matched. Confirm
            it with <Command>grove tickets attach</Command>, or drop it with{" "}
            <Command>grove tickets detach</Command>.
          </Note>
        )}

        {/* Scoped to the field that is actually missing: the rows are real, only
            their freshness is not. Naming the provider is what makes the message
            actionable — the fix is a token for THAT tracker. */}
        {rows.length > 0 && unresolvable.length > 0 && (
          <Note data-testid="tickets-degraded">
            Showing what Grove last recorded.{" "}
            {unresolvable.map((provider) => providerLabel(provider)).join(", ")}{" "}
            {unresolvable.length === 1 ? "has" : "have"} no credentials
            configured here, so live status cannot be read.
          </Note>
        )}

        {/* A different failure from a failed resolve, and a different sentence:
            nothing was asked, because the list of who to ask never arrived. */}
        {rows.length > 0 && providers.isError && (
          <Note data-testid="tickets-providers-failed">
            <span className="flex min-w-0 flex-wrap items-center gap-2">
              <span className="text-destructive">
                Could not read this project&apos;s ticket providers.
              </span>
              <span>Every row is the last value Grove recorded.</span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void providers.refetch()}
              >
                Retry
              </Button>
            </span>
          </Note>
        )}

        {live.failed > 0 && (
          <Note data-testid="tickets-error">
            <span className="flex min-w-0 flex-wrap items-center gap-2">
              <span className="text-destructive">
                {live.failed === 1 ? "One ticket" : `${live.failed} tickets`}{" "}
                could not be refreshed.
              </span>
              <span>Every row above is the last value Grove recorded.</span>
              <Button variant="outline" size="sm" onClick={live.retry}>
                Retry
              </Button>
            </span>
          </Note>
        )}
      </div>
    </PanelSection>
  );
}

/**
 * One ticket, as a row you can read rather than a chip you can only click.
 *
 * The whole row is the link when there is a URL — a bigger target than an id,
 * and the hover feedback covers everything the click would take you to. With no
 * URL it is a plain row rather than a dead link: a ref can be attached before
 * its tracker was ever reachable, and a link that goes nowhere is worse than
 * text that never claimed to.
 *
 * `phase` DEFAULTS TO NULL because that is a real state, not a missing argument:
 * a workspace whose agent reports one overall phase without naming tickets, and
 * an older daemon that sends no per-ticket rows at all, both land here — and
 * both must leave the row looking exactly as it did before this axis existed.
 */
export function TicketRow({
  ticket,
  resolving,
  phase = null,
}: {
  ticket: TicketRef;
  resolving: boolean;
  phase?: TicketPhaseMark | null;
}) {
  const state = ticketState(ticket.status, ticket.draft, ticket.kind);
  const KindIcon = ticketGlyph(ticket.kind, state);
  const kind = ticketKindLabel(ticket.kind);
  const stateWord = ticketStateLabel(state, ticket.status);
  const note = phase?.note?.trim() || null;

  const body = (
    <>
      <div className="flex min-w-0 flex-col gap-1 @md/tickets:flex-row @md/tickets:items-start @md/tickets:gap-3">
        <span className="flex min-w-0 flex-1 items-start gap-2">
          {/* The forge convention, and the reason it works without being
              taught: the SHAPE says issue-or-PR and open-or-merged-or-closed,
              and the hue only agrees with it. Read in greyscale the row loses
              nothing — which is exactly why the WORD below is unconditional. */}
          <KindIcon
            aria-hidden
            className={cn(
              "mt-0.5 size-[1em] shrink-0",
              ticketStateColour(state),
            )}
            data-testid="ticket-glyph"
            data-state={state}
          />
          <span className="sr-only">
            {kind}, {stateWord ?? "state not recorded"}:{" "}
          </span>
          <span className="flex min-w-0 flex-1 flex-col gap-0.5">
            <span className="flex min-w-0 items-baseline gap-2">
              {/* Dotted underline: the whole row is the link, but the id is the
                  part a reader points at, so it is the part that has to look
                  like a destination rather than a label. */}
              <span className="shrink-0 text-xs tabular-nums text-content-primary underline decoration-dotted underline-offset-2">
                {ticketIdLabel(ticket)}
              </span>
              {resolving && !ticket.title ? (
                // A skeleton only where there is genuinely nothing to show. A
                // title Grove already holds is never replaced by a loading
                // shape — stale text beats a spinner over information the
                // reader can already use.
                <Skeleton
                  className="h-4 w-40"
                  data-testid="ticket-title-loading"
                />
              ) : (
                <span className="min-w-0 flex-1 truncate text-sm text-content-primary">
                  {ticket.title ? (
                    <TicketTitle title={ticket.title} />
                  ) : (
                    <span className="text-content-tertiary">
                      No title recorded
                    </span>
                  )}
                </span>
              )}
            </span>
            {/* THE TRACKER'S OWN LINE: who tracks it, what kind of thing it is,
                what state they say it is in, and who holds it. The state word is
                the second carrier for the glyph's hue (§4.7) and is never
                omitted — a row read in greyscale, or by a reader who cannot
                separate green from red, loses nothing. `unknown` quotes the
                tracker's own word rather than inventing a controlled one. */}
            <span className="flex min-w-0 flex-wrap items-baseline gap-x-1 text-xs text-content-tertiary">
              <span>{providerLabel(ticket.provider)}</span>
              <span aria-hidden>·</span>
              <span className="capitalize">{kind}</span>
              {stateWord && (
                <>
                  <span aria-hidden>·</span>
                  <span
                    className={cn("font-medium", ticketStateColour(state))}
                    data-testid="ticket-status"
                    data-state={state}
                  >
                    {stateWord}
                  </span>
                </>
              )}
              {ticket.assignee && (
                <>
                  <span aria-hidden>·</span>
                  <span className="min-w-0 truncate">@{ticket.assignee}</span>
                </>
              )}
            </span>
          </span>
        </span>

        {/* GROVE'S CLAIM, the column a reader consults after they know what they
            are looking at. It STACKS below the identity at narrow widths rather
            than competing with the title for the same row — the phase word and
            the step are two short lines, and squeezing them beside a truncating
            title is what made the old row clip a name to nothing.

            §6's budget is unchanged and now has more headroom: `uncertain` is a
            fact about the LINK and stays `outline`, the phase reports a POSITION
            and stays quiet, and `blocked` remains the row's only `destructive`,
            riding the phase badge rather than arriving as another chip. The
            tracker's status is no longer a badge at all — it is the coloured
            word on the line above, which is where the reader was already
            looking. */}
        <span className="flex shrink-0 items-center gap-1.5" data-testid="ticket-claim">
          {ticket.ambiguous && (
            <Badge
              variant="outline"
              title="Grove inferred this link from the branch and more than one ticket matched — it may be the wrong one."
              data-testid="ticket-ambiguous"
            >
              <TriangleAlertIcon aria-hidden />
              uncertain
            </Badge>
          )}
          {/* The ticket goes in so the hover can state the TRACKER'S claim
              beside Grove's own, attributed to each. The two axes are the
              thing readers conflate, and a mark that explains only its own
              half invites it.

              The badge is the whole claim: it reads "Handoff 6/6", so a
              "Step 6 of 6" line under it said the same thing twice. */}
          <PhaseBadge phase={phase} ticket={ticket} />
          {/* NOT REPORTED IS A STATE, and it is stated. A ticket the agent has
              said nothing about must never inherit `scope` — the absence is
              the fact, and printing it is what stops a blank column reading as
              a rendering fault. */}
          {phase ? null : (
            <span className="text-xs text-content-tertiary">No phase reported</span>
          )}
        </span>
      </div>

      {/* THE AGENT'S OWN WORDS, IN FULL, ON THE ROW THAT NAMES THE TICKET. They
          used to live in a second `Ticket reports` list on the Task card, which
          restated rows already on this page and split one ticket across two
          cards. They are prose, so they wrap; a tooltip-only note would be a
          report nobody on a touch device can read.

          The wrapper indents by the glyph and its gap, so the note starts
          under the id and the tracker line. The indent is on the wrapper
          because the note's own smaller type would shrink an `em` of its own. */}
      {note && (
        <div className="min-w-0 ps-[calc(1em_+_0.5rem)]">
          <p
            className="min-w-0 break-words text-xs text-content-secondary"
            data-testid="ticket-note"
          >
            {note}
          </p>
        </div>
      )}
    </>
  );

  // The full title lives in `title` on the row, so a name clipped in a docked
  // half-width panel is still recoverable without opening the tracker.
  const shared = "flex w-full min-w-0 flex-col gap-1 px-3 py-2.5 text-start";
  if (!ticket.url) {
    return (
      <div className={shared} title={ticket.title ?? undefined}>
        {body}
      </div>
    );
  }
  return (
    <a
      href={ticket.url}
      target="_blank"
      // `noopener` as well as `noreferrer`: browsers imply it for `_blank`, and
      // a rule you can read beats a default you have to remember. Same pair
      // every response link gets — a ticket row and a citation in an answer are
      // both somewhere else, and they must not behave differently.
      rel="noopener noreferrer"
      title={ticket.title ?? ticket.url}
      className={cn(
        shared,
        "transition-colors hover:bg-muted/50",
        // INSET, because the card clips: a row is the full width of a
        // `overflow-hidden` card, so an outside ring loses its left and right
        // edges and reads as two stray rules rather than as a focus mark.
        //
        // OPAQUE, because it is the ONLY layer. shadcn draws focus as two: an
        // opaque 1px `focus-visible:border-ring` that carries the contrast, plus
        // a `ring-ring/50` glow that is decoration. This row took `outline-none`
        // and kept only the glow, so the whole affordance was a 50%-alpha halo —
        // composited against the card that is 1.85:1 light and 1.87:1 dark,
        // under the 3:1 floor a state indicator owes (WCAG 1.4.11). A keyboard
        // user could not see where they were.
        //
        // MEASURE THE COMPOSITE, NOT THE TOKEN: `--ring` alone reads 4.05 / 3.67
        // and looks compliant, which is how this shipped. The alpha is the whole
        // defect and a contrast table that lists colours cannot see it.
        "focus-visible:inset-ring-2 focus-visible:inset-ring-ring focus-visible:outline-none",
      )}
    >
      {body}
    </a>
  );
}

/**
 * A ticket title, with its code spans drawn as code and everything else left
 * exactly as the tracker wrote it.
 *
 * INLINE ONLY, and structurally so: `titleRuns` can only ever produce spans, so
 * there is no configuration under which this emits a heading, a list or a block
 * and breaks the row. See that function for why the vendored markdown renderer
 * could not be used — it takes no text input at all.
 */
function TicketTitle({ title }: { title: string }) {
  return (
    <>
      {titleRuns(title).map((run, index) =>
        run.code ? (
          // `font-mono` and nothing else: a code span inside a truncating row
          // must not bring a background or a radius, which would clip against
          // the ellipsis and read as a rendering fault.
          <code key={index} className="font-mono">
            {run.text}
          </code>
        ) : (
          <span key={index}>{run.text}</span>
        ),
      )}
    </>
  );
}

/**
 * No ticket attached — the state a user is most likely to be looking at, and the
 * one the old chip row rendered as an absent card.
 *
 * It says what would be here, how to put one here, and which trackers this
 * project can even talk to. It is a standalone alert rather than a card nested
 * inside the Tickets card, so the card body keeps one surface boundary.
 */
function TicketsEmpty({
  providers,
  failed,
  onNavigate,
}: {
  providers: TicketProviderView[] | undefined;
  failed: boolean;
  onNavigate?: (tab: PanelTab) => void;
}) {
  return (
    <PanelSection icon={<TicketIcon />} title="Tickets" summary="None linked" defaultOpen={false}>
    <Alert data-testid="tickets-empty">
      <TicketIcon aria-hidden />
      <AlertTitle>No tickets are linked</AlertTitle>
      <AlertDescription>
        <p className="text-xs text-content-tertiary">
          Attach one with{" "}
          <Command>grove tickets attach &apos;#42&apos;</Command>, name a ticket
          when you create a workspace, or let Grove infer it from a branch that
          carries the id.
        </p>
        <TrackerLine providers={providers} failed={failed} />
        {onNavigate && (
          <Button
            variant="link"
            size="sm"
            className="h-auto p-0 text-xs"
            onClick={() => onNavigate("changes")}
          >
            Review branch changes
          </Button>
        )}
      </AlertDescription>
    </Alert>
    </PanelSection>
  );
}

/**
 * Which trackers this project is wired to — the difference between "you have
 * not linked anything yet" and "nothing here could be linked".
 */
function TrackerLine({
  providers,
  failed,
}: {
  providers: TicketProviderView[] | undefined;
  failed: boolean;
}) {
  if (failed) {
    return (
      <p className="text-xs" data-testid="tickets-providers-error">
        <span className="text-destructive">
          Could not read this project&apos;s trackers.
        </span>{" "}
        The daemon answered with an error; reopen this tab to try again.
      </p>
    );
  }
  if (providers === undefined) {
    return (
      <Skeleton className="h-4 w-56" data-testid="tickets-providers-loading" />
    );
  }
  if (providers.length === 0) {
    return (
      <p className="text-xs">
        No ticket provider is enabled for this project — set one up under{" "}
        <Command>tickets</Command> in the config cascade.
      </p>
    );
  }
  return (
    <p className="text-xs" data-testid="tickets-providers">
      {providers.map((provider) => (
        <span
          key={provider.provider}
          className="mr-2 inline-flex items-center gap-1"
        >
          {providerLabel(provider.provider)}
          {provider.context && (
            <span className="font-mono">{provider.context}</span>
          )}
          {!provider.configured && <span>(no credentials)</span>}
        </span>
      ))}
    </p>
  );
}

/**
 * A list that bounds itself once it is long enough to become the page.
 *
 * `CardScroll` is the app's one bounding idiom (`max-h-*` plus native overflow),
 * and the threshold is a ROW COUNT rather than a height so a short list never
 * gains a scroller it does not need. Below it, this is a passthrough: no
 * wrapper, no scroll context, nothing for a keyboard user to fall into.
 */
function Bounded({
  rows,
  children,
}: {
  rows: number;
  children: React.ReactNode;
}) {
  if (rows <= BOUNDED_ROWS) return <>{children}</>;
  return (
    <CardScroll className="max-h-80" data-testid="tickets-bounded">
      {children}
    </CardScroll>
  );
}

/** A note under the list: metadata about the list, never louder than a row. */
function Note({ children, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      className="border-t border-border px-3 py-2.5 text-xs text-content-tertiary"
      {...props}
    >
      {children}
    </div>
  );
}

/** A literal you could retype — the one thing on this card that earns mono. */
function Command({ children }: { children: React.ReactNode }) {
  return <span className="font-mono text-content-secondary">{children}</span>;
}

/** Only a provider with credentials can answer, so only those are ever asked. */
function configuredProviders(
  providers: TicketProviderView[] | undefined,
): TicketRef["provider"][] {
  return (providers ?? [])
    .filter((provider) => provider.configured)
    .map((p) => p.provider);
}
