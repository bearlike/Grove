import type { AgentSummaryView } from "@/lib/grove/api";

/**
 * The agents a workspace's conversation can be forked ONTO, other than its own.
 *
 * Moving a conversation between two kinds of agent is something the target tool
 * has to support, and the daemon says which do (`seedable`). An agent of the
 * source's own kind is left out: the menu's same-agent fork copies it natively.
 * A source agent that has left the config has no known kind, so every seedable
 * agent is offered and the daemon decides.
 */
export function forkTargets(
  agents: readonly AgentSummaryView[] | undefined,
  sourceAgentName: string,
): AgentSummaryView[] {
  const sourceKind = agents?.find((agent) => agent.name === sourceAgentName)?.kind;
  return (agents ?? []).filter((agent) => agent.seedable && agent.kind !== sourceKind);
}
