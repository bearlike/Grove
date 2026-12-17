import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { HOST_GLYPH, NODE_GLYPH, NodeLabel } from "@/components/grove/entity";
import { admits, fleetFacets, fleetGroups, NO_FILTER, sortedFleetRows } from "@/components/grove/fleet/filter";
import { counterpartProject, fleetNodes, nodeLabel, nodeTone } from "@/lib/grove/adapters";
import { nodeKey, nodeSuffix, repoKey, repoQuery, repoRef } from "@/lib/grove/api";
import { project, snapshot, workspace } from "../fixtures/fleet";

/**
 * A fleet that spans nodes: one hub and one node, each holding the same
 * repository at the SAME path, which is the case a bare path cannot tell apart.
 */
const spanning = {
  ...snapshot([
    project("app", "/home/me/app", [workspace({ id: "here" })]),
    { ...project("app", "/home/me/app", [workspace({ id: "there" })]), node: "worker" },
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
    const there = repoRef("/home/me/app", "worker")!;
    expect(repoQuery(there, { scope: "local" }).toString()).toBe("repo=%2Fhome%2Fme%2Fapp&scope=local&node=worker");
    expect(repoKey(there)).not.toBe(repoKey(repoRef("/home/me/app", null)));
    expect(nodeKey("worker", "/x")).not.toBe(nodeKey("lab", "/x"));
    expect(nodeSuffix("worker")).toBe("?node=worker");
    expect(repoRef(null, "worker")).toBeNull();
  });
});

describe("the nodes a fleet spans", () => {
  it("lists the hub first under its own name, then each node with its projects", () => {
    expect(fleetNodes(spanning).map((host) => [host.node, host.name, host.projects.length])).toEqual([
      [null, "hub", 1],
      ["worker", "worker", 1],
    ]);
  });

  it("is empty outside a federation, where naming the one machine says nothing", () => {
    expect(fleetNodes(plain)).toEqual([]);
    expect(nodeLabel(plain, null)).toBeNull();
    expect(nodeLabel(spanning, null)).toBe("hub");
    expect(nodeLabel(spanning, "worker")).toBe("worker");
  });

  it("moves a draft to the same repository on the chosen node, else that node's first project", () => {
    const worker = fleetNodes(spanning)[1]!;
    expect(counterpartProject(worker, "app")?.node).toBe("worker");
    expect(counterpartProject(worker, "something-else")?.repo_name).toBe("app");
  });
});

describe("the fleet across nodes", () => {
  const rows = sortedFleetRows(spanning);

  it("keeps one repository on two nodes as two groups, host first and clustered by node", () => {
    expect(fleetGroups(rows, "project").map((group) => [group.repoName, group.node, Boolean(group.nodeIsHost)])).toEqual([
      ["app", "hub", true],
      ["app", "worker", false],
    ]);

    // Host projects stay together at the top even when a remote node's project
    // moved more recently; remote nodes stay grouped below in recency order.
    const multi = {
      ...snapshot([
        project("web", "/me/web", [workspace({ id: "h1", createdAt: "2026-12-04T05:00:00Z" })]),
        project("api", "/me/api", [workspace({ id: "h2", createdAt: "2026-12-04T02:00:00Z" })]),
        { ...project("api", "/vm/api", [workspace({ id: "r1", createdAt: "2026-12-04T06:00:00Z" })]), node: "worker" },
        { ...project("grove", "/vm/grove", [workspace({ id: "r2", createdAt: "2026-12-04T01:00:00Z" })]), node: "worker" },
        { ...project("lab-app", "/lab/app", [workspace({ id: "l1", createdAt: "2026-12-04T04:00:00Z" })]), node: "lab" },
      ]),
      node: "workstation",
    };
    expect(
      fleetGroups(sortedFleetRows(multi), "project").map((group) => `${group.repoName}@${group.node}`),
    ).toEqual([
      "web@workstation",
      "api@workstation",
      "api@worker",
      "grove@worker",
      "lab-app@lab",
    ]);
  });

  it("gives the local host a distinct icon and spoken label from a remote node", () => {
    expect(HOST_GLYPH).not.toBe(NODE_GLYPH);
    const hostHtml = renderToStaticMarkup(createElement(NodeLabel, { name: "workstation", host: true }));
    const remoteHtml = renderToStaticMarkup(createElement(NodeLabel, { name: "build-west-1", host: false }));
    expect(hostHtml).toContain('title="Host: workstation"');
    expect(remoteHtml).toContain('title="Remote node: build-west-1"');
    expect(hostHtml.match(/<svg[\s\S]*?<\/svg>/)?.[0]).not.toBe(remoteHtml.match(/<svg[\s\S]*?<\/svg>/)?.[0]);
  });

  it("filters by node and by runtime, and offers a node only when there is more than one", () => {
    const facets = fleetFacets(rows);
    expect(facets.nodes.map(({ node }) => node).sort()).toEqual(["hub", "worker"]);
    expect(facets.runtimes).toEqual([{ runtime: "host", count: 2 }]);
    expect(fleetFacets(sortedFleetRows(plain)).nodes).toEqual([]);

    const hideWorker = { ...NO_FILTER, hiddenNodes: ["worker"] };
    expect(rows.filter((row) => admits(row, hideWorker)).map((row) => row.workspace.state.id)).toEqual(["here"]);
    expect(rows.filter((row) => admits(row, { ...NO_FILTER, hiddenRuntimes: ["host"] }))).toEqual([]);
  });
});

describe("a node's colour", () => {
  it("is one of the six declared tokens, and the same for the same name every time", () => {
    for (const name of ["workstation", "build-west-1", "", "节点"]) {
      expect(nodeTone(name)).toMatch(/^var\(--node-[1-6]\)$/);
      expect(nodeTone(name)).toBe(nodeTone(name));
    }
    expect(nodeTone("workstation")).not.toBe(nodeTone("build-west-1"));
  });
});
