/**
 * What was added to a tree to make it binary, said next to the trees. The
 * added nodes are drawn grey; these lines say why.
 */

import type { DatasetsResponse, PairSummary } from "../api/types";
import { treeName } from "../names";

/** The legend's name for the grey of added branches. */
export const ADDED_LABEL = "Added to make the tree binary";

/** Whether a tree has nodes its file does not: a re-root can leave none. */
export function hasAdded(id: string, datasets: DatasetsResponse | null): boolean {
  const tree = datasets?.trees.find((candidate) => candidate.id === id);
  return Boolean(tree?.resolved_root || tree?.added_nodes);
}

export function resolutionNotes(pair: PairSummary, datasets: DatasetsResponse | null): string[] {
  return [pair.left, pair.right].flatMap((id) => {
    const tree = datasets?.trees.find((candidate) => candidate.id === id);
    if (!tree) return [];
    const name = treeName(id, datasets);
    const notes: string[] = [];
    if (tree.resolved_root) {
      notes.push(
        `${name}: the file is unrooted (three children at its root); PhyloDelta rooted it ` +
          "on the longest branch, adding one branch not in the file (grey).",
      );
    }
    if (tree.polytomies) {
      const many = tree.polytomies === 1 ? "polytomy" : "polytomies";
      notes.push(
        `${name}: ${tree.polytomies} ${many} resolved arbitrarily ` +
          `(${tree.added_nodes ?? 0} nodes added, grey); differences inside them have no meaning.`,
      );
    }
    return notes;
  });
}
