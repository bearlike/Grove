"use client";

import type { ReactNode } from "react";

import { ProjectPill } from "./project-pill";
import { RuntimePill } from "./runtime-pill";
import { WorkingDirectoryPill } from "./working-directory-pill";
import { LAUNCH_TESTIDS } from "../launch-state";

/** The node determines which projects and directories are available. */
export function LaunchControlRow(): ReactNode {
  return (
    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-0.5 gap-y-1" data-testid={LAUNCH_TESTIDS.controls}>
      <RuntimePill />
      <ProjectPill />
      <WorkingDirectoryPill />
    </div>
  );
}
