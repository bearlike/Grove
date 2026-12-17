import { NodeLabel, ProjectLabel } from "@/components/grove/entity";
import { workspaceCountLabel } from "./filter";

const HEADING = "flex min-w-0 items-center justify-between gap-3 text-xs font-medium text-content-secondary";

/** Only populated groups reach this heading; a project is not an empty-state card. */
export function ProjectHeading({
  name,
  node,
  nodeIsHost,
  count,
}: {
  name: string;
  /** The node holding the checkout, when the fleet spans more than one. */
  node: string | null;
  nodeIsHost?: boolean;
  count: number;
}): React.ReactNode {
  return (
    <h2 className={HEADING} data-testid="fleet-project-heading">
      <span className="flex min-w-0 items-center gap-2">
        <ProjectLabel name={name} />
        {node ? <NodeLabel name={node} host={nodeIsHost} className="font-normal text-content-tertiary" /> : null}
      </span>
      <span className="shrink-0 font-normal tabular-nums text-content-tertiary">
        {workspaceCountLabel(count, count)}
      </span>
    </h2>
  );
}

