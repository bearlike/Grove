"use client";

import { useEffect, useRef } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { ArrowLeftIcon, ArrowRightIcon, ExternalLinkIcon, XIcon } from "lucide-react";
import { TourProvider, useTour, type PopoverContentProps, type StepType } from "@reactour/tour";
import { useQueryClient } from "@tanstack/react-query";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";

import type { DashboardSnapshotView, InboxUnreadView } from "@/lib/grove/api";
import { groveKeys } from "@/lib/grove/hooks/keys";
import { useActivityStream } from "@/lib/grove/hooks";
import { useSidebarUi } from "@/components/grove/shell/sidebar-state";
import { installDemoInterceptor } from "./demo-interceptor";
import {
  DEMO_INBOX_THREAD_ID,
  DEMO_WORKSPACE_ID,
  demoInboxList,
  withDemoWorkspace,
  withoutDemoWorkspace,
} from "./demo-workspace";
import { hasSeen, markSeen, useOnboardingUi } from "./onboarding-store";
import { ONBOARDING_STEPS, type OnboardingStep } from "./steps";

/**
 * The guided tour, mounted ONCE in the shell.
 *
 * WHY reactour and not a composition of the vendored `Popover`: a tour is a
 * mask with a hole cut over a live element plus a popover positioned against
 * that hole, tracking it through resize and mutation. Radix's popover anchors
 * to a trigger it owns and knows nothing about masks; reactour is ~100 KB
 * unpacked and does exactly this job. It is styled entirely at the theme
 * boundary (`.reactour__popover` / `.reactour__mask` in `globals.css`) and its
 * content is rendered by `TourCard` below, so nothing in this tree names a
 * colour, a radius or a shadow — the same rule every other Grove component
 * lives under.
 *
 * The tour spans TWO routes — the landing composer and one workspace — and the
 * bridge below navigates between them as the steps demand. The store owns
 * `open` because the account menu (rail) and the welcome trigger (page) share
 * no parent below the shell — the same reason the annotation pane's request is
 * a store.
 */
export function OnboardingTour({ children }: { children: React.ReactNode }) {
  return (
    <TourProvider
      steps={[]}
      ContentComponent={TourCard}
      showBadge={false}
      showCloseButton={false}
      showNavigation={false}
      padding={{ mask: 6, popover: 12 }}
      // GEOMETRY only, never a colour: the mask's cut-out is an SVG rect whose
      // corner reactour sets from this value alone (a stylesheet cannot reach
      // an SVG attribute), so the container radius is restated here as a
      // number. Every colour, edge and shadow is `globals.css`'s.
      styles={{ maskArea: (base) => ({ ...base, rx: 6 }) }}
      // The click-through rect over the hole is the one element sitting exactly
      // on the anchor, so it carries the glow; the class is styled at the theme
      // boundary (`.tour-highlight` in `globals.css`), never here.
      highlightedMaskClassName="tour-highlight"
      // The mask is a scrim, never a click target: dismissing by accident on
      // the first stray click is how a tour gets abandoned at step two.
      onClickMask={() => undefined}
      disableInteraction
      // A step that has just navigated has no anchor for a frame or two;
      // drawing the mask and popover against an empty rectangle is the
      // "popover at the page origin" failure. Nothing renders until the
      // anchor exists, and the refresh below re-measures the moment it does.
      // `TourProvider` spreads every prop onto `Tour`, which reads this one;
      // only the provider's TYPE omits it, hence the cast.
      {...({ disableWhenSelectorFalsy: true } as object)}
      // Every anchor sits under the vendored `TooltipProvider`; locking focus
      // inside the popover would trap keyboard users away from the composer.
      disableFocusLock
      scrollSmooth
      accessibilityOptions={{
        ariaLabelledBy: "onboarding-title",
        closeButtonAriaLabel: "Close tour",
        showNavigationScreenReaders: true,
      }}
    >
      <TourBridge />
      {children}
    </TourProvider>
  );
}

/** reactour's shape of our steps: one popover per stop, positioned as the step asks. */
function toReactour(steps: readonly OnboardingStep[]): StepType[] {
  return steps.map((step): StepType => ({
    selector: step.selector,
    // Reactour bottom-aligns tall targets, which sends the card from the top
    // to the bottom of the viewport as the composer gives way to the editor.
    // Centre beside the target when there is room, otherwise let it flip.
    position: ({ left, right, top, bottom, width, height, windowWidth, windowHeight }) => {
      const gap = (step.padding?.[0] ?? 6) + 4;
      const y = Math.max(12, Math.min((top + bottom - height) / 2, windowHeight - height - 12));
      if (step.position === "left" && left >= width + gap + 12) return [left - width - gap, y];
      if (step.position === "right" && right + width + gap + 12 <= windowWidth) return [right + gap, y];
      return step.position ?? "bottom";
    },
    content: step.title,
    ...(step.highlight ? { highlightedSelectors: [...step.highlight] } : {}),
    ...(step.padding ? { padding: { mask: [...step.padding] } } : {}),
  }));
}

/** `/w/<id>` → id, else null. */
function workspaceIdOf(pathname: string): string | null {
  const match = /^\/w\/([^/]+)/.exec(pathname);
  return match?.[1] ?? null;
}

/**
 * Wires the store's `open` to reactour's, and does the three things the tour
 * cannot do for itself: serve the demo workspace while it is open, put the
 * page each step needs on screen (route, expanded rail), and hand each step's
 * demand to the page before the step is shown.
 */
function TourBridge(): null {
  const { isOpen, setIsOpen, currentStep, setCurrentStep, setSteps } = useTour();
  const open = useOnboardingUi((state) => state.open);
  const setOpen = useOnboardingUi((state) => state.setOpen);
  const demandFor = useOnboardingUi((state) => state.demandFor);
  const setCollapsed = useSidebarUi((state) => state.setCollapsed);
  const pathname = usePathname();
  const router = useRouter();
  const queryClient = useQueryClient();
  const { reconnect } = useActivityStream();

  // THE TOUR WALKS ONE FICTIONAL WORKSPACE, NEVER A REAL ONE. Picking "the most
  // recent workspace" showed every reader a different page — an empty Info
  // tab, no tickets, whatever the terminal happened to be doing — and the step
  // text could only hedge. `demo-workspace.ts` is a fully populated workspace
  // with an open diagram, and `demo-interceptor.ts` serves it from the browser
  // for exactly as long as the tour is open; nothing reaches the daemon.
  const steps = ONBOARDING_STEPS;
  const step: OnboardingStep | undefined = steps[currentStep];

  // reactour keeps `steps` in its own state, seeded once from the prop, so a
  // changed list has to be pushed in. `setSteps` is not stable across renders
  // in reactour's own typing, so it is deliberately left out of the deps.
  const publishSteps = useOnboardingUi((state) => state.setSteps);
  useEffect(() => {
    setSteps?.(toReactour(steps));
    publishSteps(steps);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [steps, publishSteps]);

  // Store → reactour. Opening installs the demo, expands the rail so its
  // anchors have a rectangle, and starts from the first step. The demo is
  // uninstalled on close and the caches it answered are dropped, so a reader
  // who stays on the demo route after the tour sees an honest 404 rather than
  // a workspace the daemon has never heard of.
  const uninstall = useRef<(() => void) | null>(null);
  useEffect(() => {
    if (open && !isOpen) {
      uninstall.current ??= installDemoInterceptor();
      // THE SNAPSHOT IS WRITTEN INTO THE CACHE, NOT INVALIDATED. The daemon
      // sends a full `snapshot` frame exactly once, on connect, then deltas
      // only; and while the stream is healthy the activity query's interval
      // is off, so an invalidate here is a no-op. The interceptor's splice
      // covers a FUTURE connect and the fallback poll; this write is what
      // makes the demo exist right now — and without it `primarySessionId`
      // is null and the transcript shows "Pick a session to follow" until
      // some unrelated reconnect happens to deliver a snapshot.
      queryClient.setQueryData<DashboardSnapshotView>(groveKeys.activity, (current) =>
        current ? withDemoWorkspace(current) : current,
      );
      queryClient.removeQueries({ queryKey: groveKeys.inbox });
      queryClient.setQueryData<InboxUnreadView>(groveKeys.inboxUnread, {
        unread: demoInboxList(new URLSearchParams()).unread,
      });
      // THE LIVE STREAM IS RE-SUBSCRIBED THROUGH THE INTERCEPTOR. The splice
      // only wraps an `EventSource` constructed after install; the one the
      // shell opened on load is not, and its connect snapshot can still be in
      // flight when the tour opens (measured: the frame landed ~500 ms after
      // the tour did). That frame is adopted whole, without the demo, and the
      // write above is overwritten before the workspace page reads it.
      reconnect();
      setCollapsed(false);
      setCurrentStep(0);
      markSeen();
      setIsOpen(true);
    }
    if (!open && isOpen) setIsOpen(false);
  }, [open, isOpen, queryClient, reconnect, setCollapsed, setCurrentStep, setIsOpen]);

  // reactour → store, so Escape and the close control clear the store too.
  // Only a close reactour PERFORMED is mirrored: on the render that opens the
  // store, `isOpen` is still false and mirroring that would close the tour
  // before it opened.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (isOpen) wasOpen.current = true;
    else if (wasOpen.current) {
      wasOpen.current = false;
      uninstall.current?.();
      uninstall.current = null;
      const at = window.location.pathname;
      const onDemoThread =
        at === "/inbox" && new URLSearchParams(window.location.search).get("c") === DEMO_INBOX_THREAD_ID;
      if (workspaceIdOf(at) === DEMO_WORKSPACE_ID || onDemoThread || at === "/fleet") router.push("/");
      queryClient.removeQueries({ queryKey: groveKeys.workspace(DEMO_WORKSPACE_ID) });
      queryClient.removeQueries({ queryKey: groveKeys.inbox });
      void queryClient.invalidateQueries({ queryKey: groveKeys.inbox });
      queryClient.setQueryData<DashboardSnapshotView>(groveKeys.activity, (current) =>
        current ? withoutDemoWorkspace(current) : current,
      );
      setOpen(false);
      // Left waiting for the landing page, which clears the brief the tour typed.
      demandFor({ kind: "reset" });
    }
  }, [demandFor, isOpen, queryClient, router, setOpen]);

  // Each step puts its page on screen, then posts its demand. The demand
  // waits in the store until the page that owns it mounts and takes it, so
  // "navigate and select a tab" is one step rather than two.
  useEffect(() => {
    if (!isOpen || !step) return;
    const want =
      step.route === "landing"
        ? "/"
        : step.route === "fleet"
          ? "/fleet"
          : step.route === "workspace"
            ? `/w/${DEMO_WORKSPACE_ID}`
            : step.route === "inbox"
              ? `/inbox?c=${DEMO_INBOX_THREAD_ID}`
              : null;
    const here = typeof window === "undefined" ? pathname : `${pathname}${window.location.search}`;
    if (want && here !== want) router.push(want);
    if (step.demand) demandFor(step.demand);
    // Staging is asynchronous. Back goes to a step with no demand of its own.
    if (step.demand?.kind === "annotate") {
      return () => { useOnboardingUi.getState().take(["annotate"]); };
    }
  }, [demandFor, isOpen, pathname, router, step]);

  // KEEP THE GEOMETRY HONEST. reactour measures its anchor on mount and on a
  // window `resize`, and on nothing else — so a chip staged by a demand, a
  // pane opening beside the page or a route that finished rendering after the
  // step began all left the hole and the popover where the anchor USED to be,
  // until the reader happened to resize (or return to the tab, which refetches
  // and remounts). A `resize` event is the one refresh input it exposes, so a
  // MutationObserver over the document and a ResizeObserver on the anchor's
  // ancestors both funnel into one, coalesced per frame. Cheap: it only runs
  // while the tour is open.
  //
  // THE DISPATCH IS GATED ON THE ANCHOR'S RECT ACTUALLY CHANGING. reactour's
  // popover answers every `resize` by re-measuring itself into fresh state,
  // which restyles its own element, which a mutation observer sees — so an
  // ungated observer→resize→restyle→observer cycle pegs the main thread.
  // Comparing the anchor's rectangle (and its presence) to the last one
  // dispatched is what breaks the cycle: reactour's own restyling moves the
  // anchor by nothing.
  useEffect(() => {
    if (!isOpen || !step) return;
    let frame = 0;
    let last = "";
    // A stop about a menu shows the menu: the trigger is clicked open the way
    // a reader would, re-opened if a stray click dismissed it, and closed on
    // the way out. Bounded, because a disabled trigger never opens.
    let opens = 0;
    const trigger = (): HTMLElement | null => (step.open ? document.querySelector<HTMLElement>(step.open) : null);
    const refresh = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        const menu = trigger();
        if (menu && menu.getAttribute("aria-expanded") !== "true" && opens < 20) {
          opens += 1;
          menu.click();
        }
        // Every rectangle the hole is cut from, so a menu that mounted beside
        // an unmoved trigger still re-measures.
        const key = [step.selector, ...(step.highlight ?? [])]
          .map((selector) => {
            const rect = document.querySelector(selector)?.getBoundingClientRect();
            return rect
              ? `${Math.round(rect.x)},${Math.round(rect.y)},${Math.round(rect.width)},${Math.round(rect.height)}`
              : "none";
          })
          .join("|");
        if (key === last) return;
        last = key;
        window.dispatchEvent(new Event("resize"));
      });
    };
    const mutations = new MutationObserver(refresh);
    mutations.observe(document.body, { childList: true, subtree: true });
    // Smooth scrolling, pane transitions and images decoding all move the
    // anchor without adding a node; a slow poll catches what mutations miss.
    const settle = window.setInterval(refresh, 200);
    refresh();
    return () => {
      mutations.disconnect();
      window.clearInterval(settle);
      if (frame) window.cancelAnimationFrame(frame);
      // After this commit: a click flushes React, which cannot run inside a cleanup.
      const menu = trigger();
      window.setTimeout(() => {
        if (menu?.getAttribute("aria-expanded") === "true") menu.click();
      });
    };
  }, [isOpen, step]);

  // A first visit opens the tour once, after the landing page has painted. The
  // check runs in an effect, never at render: `localStorage` does not exist on
  // the server and reading it during render is a hydration mismatch.
  useEffect(() => {
    if (pathname !== "/" || hasSeen()) return;
    const timer = window.setTimeout(() => setOpen(true), 600);
    return () => window.clearTimeout(timer);
  }, [pathname, setOpen]);

  return null;
}

/** Keep the controls mounted and focused while the example changes. */
function TourCard({ currentStep, setCurrentStep, setIsOpen, steps }: PopoverContentProps) {
  const first = currentStep === 0;
  const last = currentStep === steps.length - 1;
  const { resolvedTheme } = useTheme();
  const previewTheme = resolvedTheme === "dark" ? "light" : "dark";
  const step = useTourStep(currentStep);
  if (!step) return null;

  return (
    <div className="flex flex-col gap-6" data-testid="onboarding-card" data-step={currentStep}>
      <div className="flex flex-col gap-4" aria-live="polite" aria-atomic="true">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xl font-semibold text-content-primary" id="onboarding-title">
            {step.title}
          </h2>
          <TooltipIconButton
            tooltip="Close tour (Esc)"
            aria-label="Close tour"
            aria-keyshortcuts="Escape"
            variant="secondary"
            side="left"
            className="size-7 min-h-[24px] min-w-[24px] shrink-0"
            onClick={() => setIsOpen(false)}
            data-testid="onboarding-close"
          >
            <XIcon className="size-4" />
          </TooltipIconButton>
        </div>
        <p className="text-base text-content-secondary">{step.body}</p>
      </div>
      {step.scene === null ? (
        <Button asChild variant="outline">
          <a href="https://github.com/bearlike/Grove/issues" target="_blank" rel="noopener noreferrer">
            Grove Issues on GitHub
            <ExternalLinkIcon aria-hidden />
          </a>
        </Button>
      ) : (
        <img
          className="tour-preview"
          src={`/onboarding/previews/${step.scene}-${previewTheme}.webp`}
          width={672}
          height={348}
          alt=""
        />
      )}
      <div className="flex flex-wrap items-center gap-2">
        <span className="me-auto text-sm text-content-tertiary tabular-nums">
          {currentStep + 1} of {steps.length}
        </span>
        <Button
          variant="outline"
          aria-keyshortcuts={first ? undefined : "ArrowLeft"}
          onClick={() => first ? setIsOpen(false) : setCurrentStep(currentStep - 1)}
          data-testid="onboarding-back"
        >
          {!first && <Kbd aria-hidden><ArrowLeftIcon className="size-3.5" /></Kbd>}
          {first ? "Skip" : "Back"}
        </Button>
        <Button
          aria-keyshortcuts={last ? undefined : "ArrowRight"}
          onClick={() => last ? setIsOpen(false) : setCurrentStep(currentStep + 1)}
          data-testid="onboarding-next"
        >
          {last ? "Finish" : "Continue"}
          {!last && <Kbd aria-hidden><ArrowRightIcon className="size-3.5" /></Kbd>}
        </Button>
      </div>
    </div>
  );
}

/**
 * The Grove step behind reactour's index. The bridge and the card both need
 * the built list; rebuilding it from the same pinned context is cheaper than
 * threading it through reactour's `meta` string.
 */
function useTourStep(index: number): OnboardingStep | undefined {
  const steps = useOnboardingUi((state) => state.steps);
  return steps[index];
}
