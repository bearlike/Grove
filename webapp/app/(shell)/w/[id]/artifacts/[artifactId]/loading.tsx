import { ShellHeader } from "@/components/grove/shell/shell-header";
import { Skeleton } from "@/components/ui/skeleton";

/**
 * Covers the wait `generateMetadata` in `./page.tsx` introduces, in the shape
 * the page itself loads in. Without it the workspace's own `loading.tsx` one
 * segment up would show a transcript skeleton on a page that has no transcript.
 */
export default function Loading() {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <ShellHeader title="Artifact" />
      <div className="relative min-h-0 flex-1">
        <Skeleton className="absolute inset-0" aria-hidden />
      </div>
    </div>
  );
}
