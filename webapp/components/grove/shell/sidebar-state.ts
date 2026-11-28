"use client";

import { useEffect } from "react";
import { create } from "zustand";

import { shellTransition } from "./shell-motion";

/** Where the collapse preference is remembered across navigations and reloads. */
const STORAGE_KEY = "grove.sidebar.collapsed";

interface SidebarUi {
  readonly collapsed: boolean;
  readonly mobileOpen: boolean;
  /** Collapsed, but floating over the page while the pointer rests on the toggle or the rail. Never stored. */
  readonly peek: boolean;
  setCollapsed(collapsed: boolean): void;
  toggleCollapsed(): void;
  setMobileOpen(open: boolean): void;
}

/**
 * Whether the rail is collapsed, and whether the mobile sheet is open.
 *
 * A store rather than props because the toggle and the rail have no common
 * parent below the shell: the header is rendered by each PAGE (so a page can
 * supply its own title and actions) while the rail is rendered by the layout.
 *
 * The default is EXPANDED, unlike assistant-ui's own demo. That demo is a
 * single thread, so its list is nearly always noise; a Grove fleet is the
 * thing you navigate all day.
 */
export const useSidebarUi = create<SidebarUi>((set) => ({
  collapsed: false,
  mobileOpen: false,
  peek: false,
  // A person opening or closing the rail slides it; see `shellTransition`.
  setCollapsed: (collapsed) =>
    shellTransition(() => set({ collapsed: remember(collapsed), peek: false })),
  toggleCollapsed: () =>
    shellTransition(() => set((state) => ({ collapsed: remember(!state.collapsed), peek: false }))),
  setMobileOpen: (mobileOpen) => set({ mobileOpen }),
}));

let peekTimer: ReturnType<typeof setTimeout> | undefined;

/**
 * The pointer entered (`true`) or left (`false`) the toggle or the peeking
 * rail. Leaving waits a moment, so crossing the gap between the two — or
 * brushing past the edge — does not drop the rail.
 */
export function hoverRail(inside: boolean): void {
  clearTimeout(peekTimer);
  if (inside) {
    if (useSidebarUi.getState().collapsed) useSidebarUi.setState({ peek: true });
    return;
  }
  peekTimer = setTimeout(() => useSidebarUi.setState({ peek: false }), 200);
}

/** Routes whose page IS the fleet, so the rail's copy of it is redundant width. */
const AUTO_COLLAPSE_ROUTES: readonly string[] = ["/fleet"];

/**
 * Collapse the rail on routes that render the whole fleet in the page, and put
 * it back on leaving. Call ONCE, from the shell.
 *
 * This bypasses `setCollapsed` on purpose: the route is making a temporary
 * claim on the space, not changing what the person prefers, so the stored
 * preference is read on leave rather than overwritten on arrival. A ⌘B while
 * on the route still writes the preference, which is what a deliberate toggle
 * means.
 */
export function useRouteCollapse(pathname: string): void {
  const auto = AUTO_COLLAPSE_ROUTES.includes(pathname);
  useEffect(() => {
    if (!auto) return;
    useSidebarUi.setState({ collapsed: true });
    return () => {
      const stored = window.localStorage.getItem(STORAGE_KEY);
      useSidebarUi.setState({ collapsed: stored === "true" });
    };
  }, [auto]);
}

function remember(collapsed: boolean): boolean {
  if (typeof window !== "undefined") {
    window.localStorage.setItem(STORAGE_KEY, String(collapsed));
  }
  return collapsed;
}

/**
 * Restore the remembered collapse state and bind ⌘B / Ctrl+B. Call ONCE, from
 * the shell.
 *
 * The restore is an effect rather than the store's initial value on purpose:
 * reading `localStorage` during render would make the server's HTML and the
 * client's first paint disagree, which React reports as a hydration mismatch.
 * The rail therefore renders expanded for one frame before flipping — the
 * width transition makes that read as the rail opening, not as a glitch.
 */
export function useSidebarShortcuts(): void {
  useEffect(() => {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored !== null) useSidebarUi.setState({ collapsed: stored === "true" });

    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key !== "b" || !(event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      useSidebarUi.getState().toggleCollapsed();
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
