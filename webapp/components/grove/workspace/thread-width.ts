/**
 * The transcript's horizontal geometry: its measure, and its margins.
 *
 * Upstream's centred 44rem measure is right for a chat that owns a window. Here
 * the transcript uses the pane it is given, but not without bound: an unbroken
 * line across a 34-inch display is unreadable, so the cap is generous rather
 * than absent.
 *
 * It lives in its own module, free of React, because importing the Thread pulls
 * a vendored CSS import that the unit runner cannot process — and these are the
 * decisions in that file worth pinning with a test.
 */
/*
 * ONE VALUE FOR BOTH MODES (2026-12-01). It lands on the transcript root as an
 * inherited custom property, so a value that differed by mode restyled every
 * node of the transcript on each open or close of the work panel. Measured on
 * an 11,678 node page, holding it constant cut the wait before the slide from
 * about 90ms to 30 to 50ms. The two only differed for a split pane wider than
 * 1604px, where the 70% column below would pass the 78rem cap.
 */
const THREAD_MEASURE = "min(100%, 78rem)";

export const THREAD_WIDTH = {
  split: THREAD_MEASURE,
  full: THREAD_MEASURE,
} as const;

/**
 * The gutter either side of the transcript: ONE value for the message stream,
 * the plan card and the composer, because they share one column element and
 * must line up as a single edge.
 *
 * ABOUT 15% OF THE PANE ON EACH SIDE, IN BOTH MODES (on request, 2026-11-20):
 * a column running edge to edge reads as unanchored, in a split pane as much
 * as alone. It is spelled as a 70% WIDTH on the centred column, not as
 * percentage padding, so the `full` cap above still bounds the text itself
 * and a 34-inch pane gets wider gutters instead of a longer line.
 *
 * WHY `@` and not `md:`. The pane is not the viewport, so a viewport breakpoint
 * would hand the gutters to the narrowest column. The thread root declares
 * `@container`, so the step resolves against the THREAD's own width: below it
 * (a phone, a very narrow split) 15% would leave no room to read, and the
 * column keeps upstream's flat 16px margin instead.
 */
const THREAD_GUTTER = "px-4 @2xl:w-[70%] @2xl:px-0";

export const THREAD_INSET = {
  split: THREAD_GUTTER,
  full: THREAD_GUTTER,
} as const;
