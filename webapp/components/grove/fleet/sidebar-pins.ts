import type { FleetRow } from "./types";

/**
 * Pinned rows leave their project and lead the rail as one group, newest pin
 * first; everything else keeps its order. Pins only arrange the visible rows,
 * so a pin the filter hides stays hidden.
 */
export function splitPinned(
  rows: readonly FleetRow[],
  pins: readonly string[],
): { pinned: FleetRow[]; rest: FleetRow[] } {
  const ranks = new Map(pins.map((id, index) => [id, index]));
  const rank = (row: FleetRow): number | undefined => ranks.get(row.workspace.state.id);
  return {
    pinned: rows.filter((row) => rank(row) !== undefined).sort((a, b) => rank(a)! - rank(b)!),
    rest: rows.filter((row) => rank(row) === undefined),
  };
}
