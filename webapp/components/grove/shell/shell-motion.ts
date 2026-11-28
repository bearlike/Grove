import { flushSync } from "react-dom";

/** True while a transition's own commit runs, so a nested call joins it. */
let committing = false;
/** The transition whose end clears the motion flag; a newer one supersedes it. */
let latest: ViewTransition | null = null;

/**
 * Run a shell layout change as one reflow that the browser then slides.
 *
 * Opening or closing the rail or the work panel changes the width of the
 * panels beside it. Tweening that width re-wraps every line of the transcript
 * on every frame, which is what read as squeezed text and a choppy slide. Here
 * the layout changes ONCE, inside a view transition, and the browser moves a
 * snapshot of each panel from its old box to its new one on the compositor.
 * `globals.css` names the parts while `data-shell-motion` is set and states the
 * three rules that keep a snapshot from squeezing, re-wrapping or ghosting.
 *
 * Args:
 *   change: The state update that moves the layout. It runs exactly once and
 *     is flushed synchronously, so the new layout exists when the browser
 *     takes its second snapshot.
 *
 * Returns:
 *   Nothing. Without the API, under reduced motion, on the server, or when
 *   called from inside another shell transition, the change simply runs.
 */
export function shellTransition(change: () => void): void {
  if (
    committing ||
    typeof document === "undefined" ||
    !document.startViewTransition ||
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  ) {
    change();
    return;
  }
  const root = document.documentElement;
  root.dataset.shellMotion = "";
  const transition = document.startViewTransition(() => {
    committing = true;
    try {
      flushSync(change);
    } finally {
      committing = false;
    }
    // The new layout exists: `globals.css` keys the new pictures' styles on this.
    root.dataset.shellMotion = "in";
  });
  latest = transition;
  // A second toggle skips the first; that rejection is expected, not an error.
  transition.ready.catch(() => {});
  void transition.finished.finally(() => {
    if (latest === transition) delete root.dataset.shellMotion;
  });
}
