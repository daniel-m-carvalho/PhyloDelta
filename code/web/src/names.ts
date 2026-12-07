/**
 * What to call a tree or a comparison on screen: the name typed at upload,
 * falling back to the id (a handle such as `0603c72037c7`) only when nothing
 * was named.
 */

import type { DatasetsResponse, PairSummary } from "./api/types";

export function treeName(treeId: string, datasets: DatasetsResponse | null): string {
  const tree = datasets?.trees.find((candidate) => candidate.id === treeId);
  return tree?.display_name?.trim() || treeId;
}

export function pairName(pair: PairSummary, datasets: DatasetsResponse | null): string {
  return (
    pair.display_name?.trim() ||
    `${treeName(pair.left, datasets)} vs ${treeName(pair.right, datasets)}`
  );
}
