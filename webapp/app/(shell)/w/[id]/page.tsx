import type { Metadata } from "next";

import { Workspace } from "@/components/grove/workspace";
import { workspaceRecord, workspaceTitleOf } from "@/lib/grove/workspace-record.server";

/**
 * The one route that can honestly name what it is showing.
 *
 * A workspace `title` is a sentence a HUMAN typed into the create dialog —
 * "Frontend UI migration" — so it is safe in a tab, a screenshot and a bookmark
 * in a way none of this route's other strings are. The id is an identifier and
 * the repo root is a host path; the title is the only field that names the
 * *work* rather than the machine.
 *
 * IT FALLS BACK TO A NOUN, NEVER TO THE ID. Twenty tabs reading "Workspace" is
 * a mild failure; one tab reading `59d472a0b0ef…` is a worse one, because it is
 * both unreadable and an identifier leaking into the least private surface the
 * app has. Every failure below — no cookie, revoked session, dead daemon,
 * unknown workspace, a title that is not a usable string — lands on that noun.
 * The read itself is `workspaceRecord`, shared with the artifact page.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ id: string }>;
}): Promise<Metadata> {
  const { id } = await params;
  return { title: workspaceTitleOf(await workspaceRecord(id)) ?? "Workspace" };
}

/**
 * The workspace surface: transcript + work panel.
 *
 * The header is rendered by `Workspace`, not here: the breadcrumb wants the
 * workspace title and this route knows only the id.
 */
export default async function WorkspacePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <Workspace id={id} />;
}
