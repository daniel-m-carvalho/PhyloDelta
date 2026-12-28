import { describe, expect, it } from "vitest";
import type { NewickNode } from "./types";
import { ADDED_COLOR, buildGraph, BRANCH_COLOR, LEADER_COLOR, type LayoutNode } from "./layout";
import { orderByName } from "./model";

/** root(a, b(c, d)) — asymmetric, so depth and distance differ per tip. */
function tree(): NewickNode {
  return {
    name: "root",
    branchset: [
      { name: "a", length: 5 },
      {
        name: "b",
        length: 1,
        branchset: [
          { name: "c", length: 1 },
          { name: "d", length: 1 },
        ],
      },
    ],
  };
}

const never = () => false;

function leaves(nodeMap: Map<string, LayoutNode>): LayoutNode[] {
  return [...nodeMap.values()].filter((n) => n.isLeaf);
}

describe("buildGraph — graph construction", () => {
  it("returns a graph plus a lookup of real nodes", () => {
    const { graph, nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    expect(graph.order).toBeGreaterThan(0);
    expect(nodeMap.size).toBeGreaterThan(0);
  });

  it("excludes invisible connector nodes from the node map", () => {
    // v_*/h_* helpers exist in the graph to draw the rectangular elbows, but
    // they are not real tree nodes and operators must not see them.
    const { graph, nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    for (const id of nodeMap.keys()) {
      expect(id.startsWith("v_")).toBe(false);
      expect(id.startsWith("h_")).toBe(false);
    }
    expect(graph.order).toBeGreaterThan(nodeMap.size); // connectors do exist
  });

  it("maps every layout node back to its source tree node", () => {
    const { nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    for (const n of nodeMap.values()) expect(n.source).toBeDefined();
  });

  it("gives every edge a nodeId so operators can style connector edges", () => {
    // Connector endpoints are invisible helpers, so the edge carries the real
    // node it visually belongs to — how comparison coloring reaches branches.
    const { graph } = buildGraph(tree(), never, 100, "cladogram");
    graph.forEachEdge((_e, attrs) => {
      expect(attrs.nodeId).toBeTruthy();
    });
  });

  it("colors branches with the default branch color", () => {
    const { graph } = buildGraph(tree(), never, 100, "cladogram");
    graph.forEachEdge((_e, attrs) => expect(attrs.color).toBe(BRANCH_COLOR));
  });
});

describe("buildGraph — terminal alignment", () => {
  it("aligns every tip to a common x so bars share a baseline", () => {
    const { nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    const xs = new Set(leaves(nodeMap).map((n) => n.x));
    expect(xs.size).toBe(1); // all tips in one column
  });

  it("aligns tips in phylogram mode too, despite differing distances", () => {
    const { nodeMap } = buildGraph(tree(), never, 100, "phylogram");
    const xs = new Set(leaves(nodeMap).map((n) => n.x));
    expect(xs.size).toBe(1);
  });

  it("gives each leaf a distinct y", () => {
    const { nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    const ys = leaves(nodeMap).map((n) => n.y);
    expect(new Set(ys).size).toBe(ys.length);
  });
});

describe("buildGraph — layout modes", () => {
  it("cladogram places internal nodes by depth", () => {
    const { nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    const root = nodeMap.get("named_root")!;
    const b = nodeMap.get("named_b")!;
    expect(root.x).toBeLessThan(b.x); // deeper node sits further right
  });

  it("phylogram places internal nodes by cumulative branch length", () => {
    const clad = buildGraph(tree(), never, 100, "cladogram").nodeMap.get("named_b")!;
    const phylo = buildGraph(tree(), never, 100, "phylogram").nodeMap.get("named_b")!;
    // Same node, different x rule — the two modes must not agree by accident.
    expect(phylo.x).not.toBe(clad.x);
  });
});

describe("buildGraph — phylogram tips", () => {
  it("ends each tip's branch at its real distance, not at the aligned column", () => {
    const { nodeMap } = buildGraph(tree(), never, 100, "phylogram");
    const tips = leaves(nodeMap);
    // Aligned for labels and bars, as before...
    expect(new Set(tips.map((n) => n.x)).size).toBe(1);
    // ...but the branch stops where the tree says, and tips differ.
    for (const tip of tips) expect(tip.branchX).toBeLessThanOrEqual(tip.x);
    expect(new Set(tips.map((n) => n.branchX)).size).toBeGreaterThan(1);
  });

  it("draws the rest as a leader that is neither branch-coloured nor owned by a node", () => {
    const { graph } = buildGraph(tree(), never, 100, "phylogram");
    const leaders = graph.filterEdges((_e, attrs) => attrs.leader === true);
    expect(leaders.length).toBeGreaterThan(0);
    for (const edge of leaders) {
      const attrs = graph.getEdgeAttributes(edge);
      expect(attrs.color).toBe(LEADER_COLOR);
      expect(attrs.nodeId).toBeUndefined();
    }
  });

  it("has no leaders and no branchX in a cladogram", () => {
    const { graph, nodeMap } = buildGraph(tree(), never, 100, "cladogram");
    expect(graph.filterEdges((_e, attrs) => attrs.leader === true)).toHaveLength(0);
    for (const tip of leaves(nodeMap)) expect(tip.branchX).toBeUndefined();
  });

  it("mirrors branchX with everything else when reflected", () => {
    const normal = buildGraph(tree(), never, 100, "phylogram", true, undefined, false);
    const mirrored = buildGraph(tree(), never, 100, "phylogram", true, undefined, true);
    for (const tip of leaves(normal.nodeMap)) {
      expect(mirrored.nodeMap.get(tip.id)!.branchX).toBeCloseTo(-tip.branchX!, 6);
    }
  });
});

describe("buildGraph — phylogram scale", () => {
  // An ultrametric tree with one long branch near the root, the shape of a
  // UPGMA slice: every leaf is 100 from the root, and the median branch is 1.
  const ultrametric = (): NewickNode => ({
    name: "r",
    branchset: [
      { name: "A", length: 100 },
      {
        name: "",
        length: 97,
        branchset: [
          { name: "B", length: 3 },
          { name: "", length: 1, branchset: [{ name: "C", length: 2 }, { name: "D", length: 2 }] },
        ],
      },
    ],
  });

  it("draws to scale by default: every leaf of an ultrametric tree ends at the same x", () => {
    const { nodeMap } = buildGraph(ultrametric(), never, 100, "phylogram");
    const ends = leaves(nodeMap).map((n) => n.branchX!);
    for (const end of ends) expect(end).toBeCloseTo(100, 6);
  });

  it("caps long branches only when asked", () => {
    const { nodeMap } = buildGraph(
      ultrametric(), never, 100, "phylogram", true, undefined, false, undefined, true,
    );
    const ends = new Set(leaves(nodeMap).map((n) => n.branchX!.toFixed(6)));
    expect(ends.size).toBeGreaterThan(1);
  });
});

describe("buildGraph — reflection", () => {
  it("mirrors x for every node when reflected", () => {
    const normal = buildGraph(tree(), never, 100, "cladogram", true, undefined, false);
    const mirrored = buildGraph(tree(), never, 100, "cladogram", true, undefined, true);

    for (const [id, node] of normal.nodeMap) {
      expect(mirrored.nodeMap.get(id)!.x).toBeCloseTo(-node.x, 6);
    }
  });

  it("leaves y untouched, so reflection is horizontal only", () => {
    const normal = buildGraph(tree(), never, 100, "cladogram", true, undefined, false);
    const mirrored = buildGraph(tree(), never, 100, "cladogram", true, undefined, true);

    for (const [id, node] of normal.nodeMap) {
      expect(mirrored.nodeMap.get(id)!.y).toBeCloseTo(node.y, 6);
    }
  });
});

describe("buildGraph — collapse and visibility", () => {
  it("renders a collapsed clade as a terminal, flagged distinctly", () => {
    const { nodeMap } = buildGraph(
      tree(),
      (n) => n.name === "b",
      100,
      "cladogram"
    );
    const collapsed = [...nodeMap.values()].find((n) => n.isCollapsed)!;

    expect(collapsed).toBeDefined();
    expect(collapsed.isLeaf).toBe(false); // collapsed != leaf, so it stays togglable
    expect(collapsed.children).toHaveLength(0); // ...but draws as a tip
  });

  it("hides the descendants of a collapsed clade", () => {
    const open = buildGraph(tree(), never, 100, "cladogram").nodeMap;
    const folded = buildGraph(tree(), (n) => n.name === "b", 100, "cladogram").nodeMap;

    expect(open.has("named_c")).toBe(true);
    expect(folded.has("named_c")).toBe(false);
  });

  it("draws internal nodes at size 0 when hidden, keeping them hit-testable in the map", () => {
    const { graph, nodeMap } = buildGraph(tree(), never, 100, "cladogram", true);
    expect(graph.getNodeAttribute("named_root", "size")).toBe(0);
    expect(nodeMap.has("named_root")).toBe(true); // still addressable by operators
  });

  it("gives internal nodes a visible size when not hidden", () => {
    const { graph } = buildGraph(tree(), never, 100, "cladogram", false);
    expect(graph.getNodeAttribute("named_root", "size")).toBeGreaterThan(0);
  });
});

describe("buildGraph — budget and ordering", () => {
  it("respects the maxNodes leaf budget", () => {
    const { nodeMap } = buildGraph(tree(), never, 2, "cladogram");
    expect(leaves(nodeMap).length).toBeLessThanOrEqual(2);
  });

  it("orders tips top-to-bottom by the child order", () => {
    const { nodeMap } = buildGraph(
      tree(),
      never,
      100,
      "cladogram",
      true,
      undefined,
      false,
      orderByName
    );
    // y descends as leaves are laid out, so sorting by -y gives display order.
    const names = leaves(nodeMap)
      .sort((p, q) => q.y - p.y)
      .map((n) => n.label);
    expect(names).toEqual(["a", "c", "d"]);
  });
});

describe("branch lengths (§27.5)", () => {
  /** root(short:1, long:100): one branch a hundred times the other. */
  const lopsided = (): NewickNode => ({
    name: "root",
    branchset: [
      { name: "short", length: 1 },
      { name: "long", length: 100 },
    ],
  });
  const tipEnd = (lengthScale: "linear" | "log", tip: string) =>
    buildGraph(lopsided(), undefined, Infinity, "phylogram", true, undefined, false, orderByName, false, lengthScale)
      .nodeMap.get(`named_${tip}`)!.branchX!;

  it("draws a phylogram's lengths linearly by default", () => {
    expect(tipEnd("linear", "short")).toBeCloseTo(1);
    expect(tipEnd("linear", "long")).toBeCloseTo(100);
  });

  it("draws them as log(1 + length) on the log scale, so a long branch no longer flattens the short", () => {
    expect(tipEnd("log", "long")).toBeCloseTo(100);
    expect(tipEnd("log", "short")).toBeCloseTo((Math.log1p(1) / Math.log1p(100)) * 100);
    expect(tipEnd("log", "short")).toBeGreaterThan(10 * tipEnd("linear", "short"));
  });

  it("leaves a cladogram as it was: it ignores lengths", () => {
    const at = (lengthScale: "linear" | "log") =>
      buildGraph(tree(), undefined, Infinity, "cladogram", true, undefined, false, orderByName, false, lengthScale)
        .nodeMap.get("named_b")!.x;
    expect(at("log")).toBe(at("linear"));
  });

  it("puts the real length on the edge that draws each branch, on either scale", () => {
    for (const scale of ["linear", "log"] as const) {
      const { graph } = buildGraph(lopsided(), undefined, Infinity, "phylogram", true, undefined, false, orderByName, false, scale);
      const lengths = graph
        .filterEdges((_e, attrs) => typeof attrs.branchLength === "number")
        .map((e) => graph.getEdgeAttribute(e, "branchLength"))
        .sort((a, b) => a - b);
      // One per branch, and never on a leader.
      expect(lengths).toEqual([1, 100]);
      expect(graph.filterEdges((_e, attrs) => attrs.leader && attrs.branchLength !== undefined)).toEqual([]);
    }
  });
});


describe("buildGraph's cost grows with the tree, not with its depth", () => {
  /**
   * A caterpillar: each internal node holds one leaf and the rest of the tree,
   * so a tree of `depth` internal nodes is `depth` levels deep — the ladder
   * shape UPGMA and NJ produce. Every read of an internal node's children is
   * counted.
   */
  function caterpillar(depth: number, counter: { reads: number }): NewickNode {
    let node: NewickNode = { name: `L${depth}` };
    for (let i = depth - 1; i >= 0; i--) {
      const children = [{ name: `L${i}` }, node];
      const inner: NewickNode = { name: "" };
      Object.defineProperty(inner, "branchset", {
        get() {
          counter.reads++;
          return children;
        },
        enumerable: true,
      });
      node = inner;
    }
    return node;
  }

  it("reads each node a fixed number of times, however deep the tree", () => {
    // The promise behind the timing test in layout.bench.test.ts, without the
    // clock: a CI runner's load can make a timing ratio say anything. Sort keys
    // that re-walked subtrees inside comparators would make a build O(n·depth);
    // folded bottom-up and memoised, each node is read a constant number of
    // times whatever the depth.
    const perNode = [200, 1600].map((depth) => {
      const counter = { reads: 0 };
      buildGraph(caterpillar(depth, counter), () => false, 100_000, "cladogram");
      return counter.reads / depth;
    });
    // 8x deeper, the same reads per node (within 10%; it is 5.98 vs 6.00).
    expect(perNode[1]).toBeLessThan(perNode[0] * 1.1);
    expect(perNode[1]).toBeLessThan(20);
  });
});

describe("buildGraph — nodes not in the source tree", () => {
  it("draws an added node's branch and fork grey, and nothing else", () => {
    const source = tree();
    source.branchset![1].added = true; // b, as if a polytomy had been resolved into it
    const { graph, nodeMap } = buildGraph(source, never, 100, "cladogram");
    const b = [...nodeMap.values()].find((n) => n.label === "b")!;
    const colours = new Map<string, string[]>();
    graph.forEachEdge((_edge, attrs) => {
      const owner = attrs.nodeId as string | undefined;
      if (owner) colours.set(owner, [...(colours.get(owner) ?? []), attrs.color as string]);
    });
    // The branch into b and b's own fork.
    expect(colours.get(b.id)).toEqual([ADDED_COLOR, ADDED_COLOR]);
    for (const [owner, list] of colours) {
      if (owner !== b.id) expect(list.every((c) => c === BRANCH_COLOR)).toBe(true);
    }
  });
});
