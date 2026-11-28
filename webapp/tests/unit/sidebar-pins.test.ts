import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { splitPinned } from "@/components/grove/fleet/sidebar-pins";
import { fleetGroups, fleetRows } from "@/components/grove/fleet/filter";
import { project, snapshot, workspace } from "@/tests/fixtures/fleet";

const rows = fleetRows(snapshot([
  project("Alpha", "/repos/alpha", [workspace({ id: "recent" }), workspace({ id: "first-pin" }), workspace({ id: "last-pin" })]),
  project("Beta", "/repos/beta", [workspace({ id: "beta" })]),
]));
const ids = (items: typeof rows): string[] => items.map((row) => row.workspace.state.id);

describe("sidebar pins", () => {
  it("lifts pins out in pin order while preserving unpinned recency and the input", () => {
    const { pinned, rest } = splitPinned(rows, ["last-pin", "first-pin"]);
    expect(ids(pinned)).toEqual(["last-pin", "first-pin"]);
    expect(ids(rest)).toEqual(["recent", "beta"]);
    expect(ids(rows)).toEqual(["recent", "first-pin", "last-pin", "beta"]);
  });

  it("ignores pins outside the visible rows and keeps filtering intact", () => {
    expect(ids(splitPinned(rows.slice(0, 1), ["missing", "last-pin"]).pinned)).toEqual([]);
    expect(ids(splitPinned(rows, []).rest)).toEqual(ids(rows));
  });

  it("gathers pins from every project into ONE group and leaves each project the rest", () => {
    const { pinned, rest } = splitPinned(rows, ["beta", "last-pin"]);
    expect(ids(pinned)).toEqual(["beta", "last-pin"]);
    // Beta's only session is pinned, so Beta has no group left to head.
    expect(fleetGroups(rest, "project").map((group) => [group.repoName, ids(group.rows)])).toEqual([
      ["Alpha", ["recent", "first-pin"]],
    ]);
  });

  it("renders the pinned group first, foldable, with no launch button", () => {
    const tree = readFileSync("components/grove/fleet/fleet-tree.tsx", "utf8");
    expect(tree).toContain("...(pinned.length > 0 ? [{ key: PINNED_GROUP, repoName: null, node: null, rows: pinned }] : []),\n          ...groups,");
    expect(tree).toContain("const groups = useMemo(() => fleetGroups(rest, groupBy), [rest, groupBy]);");
    const pinnedHeading = tree.slice(tree.indexOf("{isPinned ? ("), tree.indexOf(") : group.repoName ? ("));
    expect(pinnedHeading).toContain("Pinned");
    expect(pinnedHeading).not.toContain("launch=");
  });

  it("adds icon-led new-tab and pin actions to the existing right-click menu", () => {
    const tree = readFileSync("components/grove/fleet/fleet-tree.tsx", "utf8");
    expect(tree).toContain("onContextMenu=");
    expect(tree).toContain('pinned ? " Pinned session." : ""');
    const menu = tree.slice(tree.indexOf('<DropdownMenuContent align="end">'), tree.indexOf("</DropdownMenuContent>"));
    expect(menu).toContain('target="_blank"');
    expect(menu).toContain('rel="noopener noreferrer"');
    expect(menu).toContain("Open in new tab");
    expect(menu).toContain('pinned ? "Unpin session" : "Pin session"');
    for (const icon of ["ExternalLinkIcon", "PinIcon", "PinOffIcon", "PencilIcon", "FileTextIcon", "Trash2Icon"]) {
      expect(menu).toContain(`<${icon}`);
    }
  });
});
