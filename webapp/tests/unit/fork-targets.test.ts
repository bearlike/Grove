import { describe, expect, it } from "vitest";

import { forkTargets } from "@/components/grove/fleet/fork-targets";
import type { AgentSummaryView } from "@/lib/grove/api";
import { agentSummary } from "@/tests/fixtures/agents";

const agents = [
  agentSummary("claude", "claude_code"),
  agentSummary("codex", "codex"),
  agentSummary("opencode", "opencode", { seedable: true }),
  agentSummary("opencode-terminal", "opencode", { seedable: true }),
];
const names = (items: AgentSummaryView[]): string[] => items.map((item) => item.name);

describe("fork targets", () => {
  it("offers the agents of another kind that can take a moved conversation", () => {
    expect(names(forkTargets(agents, "claude"))).toEqual(["opencode", "opencode-terminal"]);
  });

  it("leaves an agent of the source's own kind to the native fork", () => {
    expect(forkTargets(agents, "opencode")).toEqual([]);
  });

  it("offers every seedable agent when the source agent has left the config", () => {
    expect(names(forkTargets(agents, "retired"))).toEqual(["opencode", "opencode-terminal"]);
  });

  it("offers nothing before the agents have loaded", () => {
    expect(forkTargets(undefined, "claude")).toEqual([]);
  });
});
