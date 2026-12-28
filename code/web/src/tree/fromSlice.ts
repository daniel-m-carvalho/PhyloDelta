/**
 * A server slice, as the viewer wants it.
 *
 * The API speaks parallel arrays in pre-order; `phylo-tree-viewer` speaks
 * `NewickNode`. This is the seam, and it carries a way back from a node the
 * user clicked to the **stored id** the server knows it by.
 *
 * A truncated tip becomes `collapsed: true`, which the library's clade shaping
 * draws as a wedge: what is not expanded is a wedge that says how many leaves
 * it stands for, and expanding it is another request.
 */

import type { NewickNode } from "phylo-tree-viewer";
import type { TreeSlice } from "../api/types";

export interface SliceTree {
  root: NewickNode;
  /** Stored id for a node, following `origin` when the library cloned it. */
  storedIdOf: (node: NewickNode) => number | undefined;
  /** Leaves this node stands for in the FULL tree, not just in this slice. */
  trueLeafCountOf: (node: NewickNode) => number | undefined;
  /** Nodes in this slice, by stored id, so a comparison value can be found. */
  byStoredId: Map<number, NewickNode>;
  /** Index into the slice arrays, by stored id — for comparison lookups. */
  indexOfStoredId: Map<number, number>;
  truncated: Set<number>;
  /** Parent of a node, by stored id, within this slice. Absent at the root. */
  parentOfStoredId: Map<number, number>;
  /**
   * Tips that are actual leaves — not clades folded into a wedge.
   *
   * The distinction matters for cross-tree jumps: a leaf is matched by its
   * label, which is exact, while a clade is matched by best overlap, which is
   * an approximation and can be one in name only.
   */
  leaves: Set<number>;
}

/**
 * Labels that carry no identity.
 *
 * `"_"` is what the source Newick writes for an unnamed internal node. It is
 * blanked, because the layout draws a node's name as its label. Identity does
 * not travel in the name but in `metadata.storedId`, the only thing that
 * survives the library's own key generation.
 */
const UNLABELLED = new Set(["", "_"]);

export interface SliceTreeOptions {
  /**
   * Print each collapsed clade's leaf count beside it.
   *
   * Off by default. A wedge's count is the only thing there is to say about
   * it, but saying it for all of them at once is a lot of clutter, so it is a
   * switch rather than a threshold guessed here.
   */
  labelClades?: boolean;
}

/**
 * What the layout will draw beside a tip: a leaf's own label, a large clade's
 * size, or nothing.
 */
function nameFor(
  label: string,
  isWedge: boolean,
  standsFor: number,
  labelClades: boolean,
): string {
  if (!UNLABELLED.has(label)) return label;
  if (isWedge && labelClades) return `${standsFor.toLocaleString()} leaves`;
  return "";
}

/**
 * A node the viewer can draw, plus the maps that let a click reach the server.
 *
 * Throws on a malformed slice rather than rendering a partial tree: a parent
 * index pointing outside the arrays means the response and this code disagree
 * about the contract.
 */
export function treeFromSlice(
  slice: TreeSlice,
  options: SliceTreeOptions = {},
): SliceTree {
  const { id, parent, label, branch_len, true_leaf_count, truncated } = slice.nodes;
  // Values arrive aligned index-for-index with the topology, so a node's
  // similarity is read off at its own position — no join, and no lookup that
  // could reach the other tree.
  const similarity = slice.comparison?.similarity;
  // The metric's own per-node columns — MAST's moved-leaf counts, say —
  // whichever metric the slice was asked under. Null where a node is outside
  // the compared pair.
  const columns = Object.entries(slice.comparison?.columns ?? {});
  const count = id.length;
  if (count === 0) throw new Error("slice contains no nodes");

  const storedId = new WeakMap<NewickNode, number>();
  const trueLeaves = new WeakMap<NewickNode, number>();
  const byStoredId = new Map<number, NewickNode>();
  const indexOfStoredId = new Map<number, number>();
  const truncatedIds = new Set<number>();
  const parentOfStoredId = new Map<number, number>();
  const hasChildren = new Set<number>();

  const nodes: NewickNode[] = new Array(count);
  for (let k = 0; k < count; k += 1) {
    const node: NewickNode = {
      name: nameFor(label[k], truncated[k], true_leaf_count[k], options.labelClades ?? false),
      // What this node stands for in the FULL tree. The library sizes a wedge
      // and labels its tooltip from this; nothing local could work it out,
      // because a summarised clade arrives with no children to count.
      trueLeafCount: true_leaf_count[k],
      metadata: {
        storedId: id[k],
        trueLeafCount: true_leaf_count[k],
        truncated: truncated[k] ? 1 : 0,
        /**
         * How much this clade agrees with the other tree, carried on the node
         * itself.
         *
         * Not looked up by id later: a stored id is a **pre-order index within
         * one tree**, so the two trees' ids collide, and a lookup by id alone
         * could hand a panel the other tree's value.
         */
        similarity: similarity?.[k] ?? null,
        // Absent column and absent value both read as null: "not measured",
        // never 0, which would claim nothing moved. Prefixed, so a metric's
        // column cannot overwrite a field above: `column:moved`.
        ...Object.fromEntries(columns.map(([name, values]) => [`column:${name}`, values[k] ?? null])),
        // The label exactly as sent, for the menu title.
        label: label[k],
      },
    };
    const length = branch_len[k];
    if (length !== null && length !== undefined) node.length = length;
    // Added by the server to make the tree binary: the library draws it grey.
    if (slice.nodes.added?.[k]) node.added = true;
    // A truncated tip stands for a clade nobody asked to expand. Marking it
    // collapsed is what makes the library draw a wedge rather than a leaf.
    if (truncated[k]) {
      node.collapsed = true;
      truncatedIds.add(id[k]);
    }

    nodes[k] = node;
    storedId.set(node, id[k]);
    trueLeaves.set(node, true_leaf_count[k]);
    byStoredId.set(id[k], node);
    indexOfStoredId.set(id[k], k);
  }

  let root: NewickNode | undefined;
  for (let k = 0; k < count; k += 1) {
    const at = parent[k];
    if (at === -1) {
      if (root) throw new Error("slice has more than one root");
      root = nodes[k];
      continue;
    }
    if (at < 0 || at >= count) {
      throw new Error(`node ${k} has parent index ${at}, outside the slice`);
    }
    const father = nodes[at];
    (father.branchset ??= []).push(nodes[k]);
    parentOfStoredId.set(id[k], id[at]);
    hasChildren.add(id[at]);
  }
  if (!root) throw new Error("slice has no root");

  // `prepareTree` clones, leaving `origin` pointing at what it was made from,
  // so a displayed node is not identity-equal to the one built here.
  const resolve = (node: NewickNode): NewickNode => node.origin ?? node;

  return {
    root,
    storedIdOf: (node) => storedId.get(resolve(node)) ?? storedId.get(node),
    trueLeafCountOf: (node) => trueLeaves.get(resolve(node)) ?? trueLeaves.get(node),
    byStoredId,
    indexOfStoredId,
    truncated: truncatedIds,
    parentOfStoredId,
    leaves: new Set(
      id.filter((storedId) => !hasChildren.has(storedId) && !truncatedIds.has(storedId)),
    ),
  };
}
