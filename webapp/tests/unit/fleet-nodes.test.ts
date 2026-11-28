import { describe, expect, it } from "vitest";

import { admits, fleetFacets, fleetGroups, NO_FILTER, sortedFleetRows } from "@/components/grove/fleet/filter";
import { counterpartProject, fleetNodes, nodeLabel } from "@/lib/grove/adapters";
import { nodeKey, nodeSuffix, repoKey, repoQuery, repoRef } from "@/lib/grove/api";
import { project, snapshot, workspace } from "../fixtures/fleet";

/**
 * A fleet that spans nodes: one hub and one node, each holding the same
 * repository at the SAME path, which is the case a bare path cannot tell apart.
 */
const spanning = {
  ...snapshot([
    project("app", "/home/me/app", [workspace({ id: "here" })]),
    { ...project("app", "/home/me/app", [workspace({ id: "there" })]), node: "bench" },
  ]),
  node: "hub",
};
const plain = snapshot([project("app", "/home/me/app", [workspace({ id: "only" })])]);

describe("a checkout's address", () => {
  it("is the bare path on this daemon, so a plain daemon's requests and keys are unchanged", () => {
    const here = repoRef("/home/me/app", null)!;
    expect(repoKey(here)).toBe("/home/me/app");
    expect(repoQuery(here).toString()).toBe("repo=%2Fhome%2Fme%2Fapp");
    expect(nodeSuffix(null)).toBe("");
  });

  it("names its node everywhere else, and two nodes never share a key", () => {
    const there = repoRef("/home/me/app", "bench")!;
    expect(repoQuery(there, { scope: "local" }).toString()).toBe("repo=%2Fhome%2Fme%2Fapp&scope=local&node=bench");
    expect(repoKey(there)).not.toBe(repoKey(repoRef("/home/me/app", null)));
    expect(nodeKey("bench", "/x")).not.toBe(nodeKey("lab", "/x"));
    expect(nodeSuffix("bench")).toBe("?node=bench");
    expect(repoRef(null, "bench")).toBeNull();
  });
});

describe("the nodes a fleet spans", () => {
  it("lists the hub first under its own name, then each node with its projects", () => {
    expect(fleetNodes(spanning).map((host) => [host.node, host.name, host.projects.length])).toEqual([
      [null, "hub", 1],
      ["bench", "bench", 1],
    ]);
  });

  it("is empty outside a federation, where naming the one machine says nothing", () => {
    expect(fleetNodes(plain)).toEqual([]);
    expect(nodeLabel(plain, null)).toBeNull();
    expect(nodeLabel(spanning, null)).toBe("hub");
    expect(nodeLabel(spanning, "bench")).toBe("bench");
  });

  it("moves a draft to the same repository on the chosen node, else that node's first project", () => {
    const bench = fleetNodes(spanning)[1]!;
    expect(counterpartProject(bench, "app")?.node).toBe("bench");
    expect(counterpartProject(bench, "something-else")?.repo_name).toBe("app");
  });
});

describe("the fleet across nodes", () => {
  const rows = sortedFleetRows(spanning);

  it("keeps one repository on two nodes as two groups, each naming its node", () => {
    expect(fleetGroups(rows, "project").map((group) => [group.repoName, group.node]).sort()).toEqual([
      ["app", "bench"],
      ["app", "hub"],
    ]);
  });

  it("filters by node and by runtime, and offers a node only when there is more than one", () => {
    const facets = fleetFacets(rows);
    expect(facets.nodes.map(({ node }) => node).sort()).toEqual(["bench", "hub"]);
    expect(facets.runtimes).toEqual([{ runtime: "host", count: 2 }]);
    expect(fleetFacets(sortedFleetRows(plain)).nodes).toEqual([]);

    const hideBench = { ...NO_FILTER, hiddenNodes: ["bench"] };
    expect(rows.filter((row) => admits(row, hideBench)).map((row) => row.workspace.state.id)).toEqual(["here"]);
    expect(rows.filter((row) => admits(row, { ...NO_FILTER, hiddenRuntimes: ["host"] }))).toEqual([]);
  });
});
