"use client";

import { usePathname } from "next/navigation";
import { MenuIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { LoopingText, ScannedTextScope } from "@/components/grove/overflow-text";
import { sectionFor } from "@/components/grove/shell/nav";
import { useSidebarUi } from "@/components/grove/shell/sidebar-state";
import { RailToggleSlot } from "@/components/grove/shell/app-sidebar";

/** Page identification and page-owned actions, aligned with the rail's brand band.
 * The fixed desktop toggle joins this band while the rail is closed; on mobile
 * the menu button opens the sheet. The title keeps its own looping-text scope.
 */
export function ShellHeader({
  title,
  actions,
}: {
  title?: string;
  actions?: React.ReactNode;
}) {
  const pathname = usePathname();
  const collapsed = useSidebarUi((state) => state.collapsed);
  const setMobileOpen = useSidebarUi((state) => state.setMobileOpen);

  return (
    <header
      className="workspace-header flex min-w-0 shrink-0 items-center gap-2 border-b border-border px-4"
      data-testid="shell-header"
    >
      <Button
        variant="outline"
        size="icon"
        className="bg-transparent dark:bg-transparent border-edge-control size-6 min-h-[24px] min-w-[24px] shrink-0 md:hidden [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
        onClick={() => setMobileOpen(true)}
        data-testid="shell-sidebar-sheet"
      >
        <MenuIcon className="size-4" />
        <span className="sr-only">Show workspaces</span>
      </Button>

      {/* With the rail away, the shell's fixed toggle sits in this band. */}
      {collapsed ? <RailToggleSlot /> : null}


      <ScannedTextScope>
        <LoopingText className="flex-1 text-sm font-normal text-content-primary">
          {title ?? sectionFor(pathname).label}
        </LoopingText>
      </ScannedTextScope>

      {actions ? <div className="workspace-header-actions ml-auto flex min-w-0 items-center gap-2 self-stretch">{actions}</div> : null}
    </header>
  );
}
