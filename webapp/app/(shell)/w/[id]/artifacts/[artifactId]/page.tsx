import type { Metadata } from "next";

import { ArtifactPage } from "@/components/grove/workspace/artifact-page";
import { artifactName } from "@/lib/grove/adapters/artifacts";
import type { ArtifactRef } from "@/lib/grove/api";
import { workspaceRecord, workspaceTitleOf } from "@/lib/grove/workspace-record.server";

type Params = Promise<{ id: string; artifactId: string }>;

/**
 * The tab names the document first and the work it belongs to second:
 * `Plan · Frontend migration`. Both are labels a person or an agent chose.
 *
 * It falls back to a noun, never to an id or a path: an artifact's `target`
 * is an absolute host path, and only its last segment (`artifactName`) is
 * ever shown.
 */
export async function generateMetadata({ params }: { params: Params }): Promise<Metadata> {
  const { id, artifactId } = await params;
  const record = await workspaceRecord(id);
  const refs = Array.isArray(record?.artifact_refs) ? (record.artifact_refs as ArtifactRef[]) : [];
  const artifact = refs.find((ref) => ref?.id === artifactId);
  const workspace = workspaceTitleOf(record);
  if (!artifact) return { title: "Artifact" };
  return { title: workspace ? `${artifactName(artifact)} · ${workspace}` : artifactName(artifact) };
}

/** One file artifact on a page of its own, so it opens in a tab and can be bookmarked. */
export default async function Page({ params }: { params: Params }) {
  const { id, artifactId } = await params;
  return <ArtifactPage workspaceId={id} artifactId={artifactId} />;
}
