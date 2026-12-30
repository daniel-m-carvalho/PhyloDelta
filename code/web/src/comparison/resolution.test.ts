import { describe, expect, it } from "vitest";
import type { DatasetsResponse, PairSummary, TreeSummary } from "../api/types";
import { hasAdded, resolutionNotes } from "./resolution";

const tree = (id: string, extra: Partial<TreeSummary> = {}): TreeSummary => ({
  id, display_name: id, species: "", method: "", n_nodes: 3, n_leaves: 2, max_depth: 1, ...extra,
});
const pair = { left: "mario", right: "nj" } as PairSummary;

describe("resolutionNotes", () => {
  it("says nothing for trees that needed nothing added", () => {
    const datasets = { trees: [tree("mario"), tree("nj")], pairs: [], isolates: [] } as DatasetsResponse;
    expect(resolutionNotes(pair, datasets)).toEqual([]);
  });

  it("names each tree and what was added to it", () => {
    const datasets = {
      trees: [
        tree("mario", { polytomies: 9, largest_polytomy: 12, added_nodes: 31 }),
        tree("nj", { resolved_root: true }),
      ],
      pairs: [],
      isolates: [],
    } as DatasetsResponse;
    expect(resolutionNotes(pair, datasets)).toEqual([
      "mario: 9 polytomies resolved arbitrarily (31 nodes added, grey); differences inside them have no meaning.",
      "nj: the file is unrooted (three children at its root); PhyloDelta rooted it on the longest branch, adding one branch not in the file (grey).",
    ]);
  });
});

describe("hasAdded", () => {
  it("is true for a resolved polytomy or root, and false once a re-root left none", () => {
    const datasets = {
      trees: [
        tree("a", { polytomies: 2, added_nodes: 3 }),
        tree("b", { resolved_root: true }),
        tree("c", { polytomies: 1, added_nodes: 0 }),
        tree("d"),
      ],
      pairs: [],
      isolates: [],
    } as DatasetsResponse;
    expect(["a", "b", "c", "d", "gone"].map((id) => hasAdded(id, datasets))).toEqual([
      true, true, false, false, false,
    ]);
  });
});
