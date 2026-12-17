"use client";

import { useRouter } from "next/navigation";

import { ErrorState } from "@/components/elements/error-state";
import { ShellHeader } from "@/components/grove/shell/shell-header";
import { Skeleton } from "@/components/ui/skeleton";
import { artifactDetail, artifactIsDiagram, artifactName } from "@/lib/grove/adapters";
import { useArtifactAutoRefresh, useArtifactContent, useWorkspace } from "@/lib/grove/hooks";

import { ViewerBody, ViewerControls, useViewerStage } from "./artifact-viewer";

/**
 * One file artifact on a page of its own: what "Open in new tab" opens.
 *
 * It is the lightbox's document under the shell's own header. The title is the
 * artifact, the crumb before it is the workspace it belongs to, and the
 * controls are the same ones the lightbox carries.
 *
 * A link artifact has no page here; it opens at its own URL.
 */
export function ArtifactPage({
  workspaceId,
  artifactId,
}: {
  workspaceId: string;
  artifactId: string;
}): React.ReactNode {
  const router = useRouter();
  const workspace = useWorkspace(workspaceId);
  const state = workspace.data;
  const artifact =
    state?.artifact_refs?.find((ref) => ref.id === artifactId && ref.kind === "file") ?? null;
  const [auto, setAuto] = useArtifactAutoRefresh();
  const content = useArtifactContent(workspaceId, artifact?.id ?? null, auto);
  const stage = useViewerStage();

  const home = `/w/${workspaceId}`;
  const name = artifact ? artifact.target.slice(artifact.target.lastIndexOf("/") + 1) : "";
  const detail = artifact && state ? artifactDetail(artifact, [state.worktree_path, state.repo_root]) : "";

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col" data-testid="artifact-page">
      <ShellHeader
        title={artifact ? artifactName(artifact) : "Artifact"}
        parent={state ? { label: state.title, href: home } : undefined}
        actions={
          artifact ? (
            <>
              <span
                className="hidden min-w-0 truncate font-mono text-xs text-content-tertiary lg:inline"
                data-testid="artifact-page-detail"
              >
                {detail}
              </span>
              <ViewerControls
                content={content}
                name={name}
                stage={stage}
                auto={{ on: auto, set: setAuto }}
              />
            </>
          ) : undefined
        }
      />
      {artifact ? (
        <ViewerBody
          content={content}
          name={name}
          diagram={artifactIsDiagram(artifact)}
          stage={stage}
          onClose={() => router.push(home)}
        />
      ) : workspace.isError ? (
        <div className="p-4">
          <ErrorState
            title="Couldn't load this workspace"
            detail={workspace.error.message}
            retrying={workspace.isFetching}
            onRetry={() => void workspace.refetch()}
          />
        </div>
      ) : state ? (
        // Loaded, and the workspace no longer lists it: removed or deleted elsewhere.
        <div className="p-4">
          <ErrorState
            title="This artifact is no longer attached"
            detail="It was removed from the workspace or its file was deleted. Retry goes back to the workspace."
            retrying={false}
            onRetry={() => router.push(home)}
          />
        </div>
      ) : (
        <div className="relative min-h-0 flex-1">
          <Skeleton className="absolute inset-0" aria-hidden />
        </div>
      )}
    </div>
  );
}
