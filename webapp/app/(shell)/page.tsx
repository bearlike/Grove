import type { Metadata } from "next";

import { LaunchSurface } from "@/components/grove/launch";
import { ShellHeader } from "@/components/grove/shell/shell-header";
import { sectionFor } from "@/components/grove/shell/nav";

/** The launch surface's title comes from the shell destination census. */
export const metadata: Metadata = { title: sectionFor("/").label };

/** The default route starts a workspace. */
export default function LaunchPage() {
  // No header band: the launch page is the composer alone. The shell's fixed
  // rail toggle still floats top-left, and the mobile sheet button below.
  return (
    <>
      {/* Below `md` the rail is a sheet, and this band holds the only button
          that opens it. With a rail beside it the launch page stays headerless. */}
      <div className="md:hidden">
        <ShellHeader />
      </div>
      <LaunchSurface />
    </>
  );
}
