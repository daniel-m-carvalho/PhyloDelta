"""The *Vibrio* use case of the paper (Supplementary Section S7), recomputed.

Reads the two demo trees and the EnteroBase export in `datasets/` and prints
every number that section states; with an output path, writes them as JSON.

    uv run python tools/use_case.py [out.json]

How an ST gets its species, since the counts depend on it:

* only STs that are leaves of **both** trees count (17,645);
* an ST takes the most frequent `Species` value among its isolates, after
  leading and trailing spaces are removed: the export holds both
  "Vibrio parahaemolyticus" and "Vibrio parahaemolyticus ";
* an empty value is a value like any other, so an ST whose isolates mostly have
  no species recorded has none;
* a tie is two or more values sharing the highest count. It goes to the value
  that appears first in the export.

HierCC groups are assigned in the same way, and only groups of at least
`MIN_GROUP` STs count. A group is a clade when some node has exactly its leaves.

The agreement forest needs rspr (native/build_rspr.sh) and MAST the native
extension (native/build.sh).
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from phylodelta.metrics.plugins.mast import mast
from phylodelta.metrics.plugins.rf_python import rf
from phylodelta.metrics.plugins.spr import spr
from phylodelta.trees.correspondence import compute_correspondence
from phylodelta.trees.newick import TreeArrays, parse_newick_file
from phylodelta.trees.normalise import suppress_unary
from phylodelta.trees.reconcile import reconcile

DATASETS = Path(__file__).resolve().parents[3] / "datasets"
MIN_GROUP = 5
LEVELS = ["HC1090 (species)", "HC900", "HC800 (ceBG)", "HC400", "HC200", "HC90"]
#: Species whose best match is reported, besides the two discussed at length.
OTHERS = ["Vibrio vulnificus", "Vibrio fluvialis", "Vibrio anguillarum", "Vibrio mimicus"]
PARA, CHOLERAE = "Vibrio parahaemolyticus", "Vibrio cholerae"


class Clades:
    """One tree's clades, as ranges over its own leaf order."""

    def __init__(self, arrays: TreeArrays) -> None:
        end = np.asarray(arrays.subtree_end, dtype=np.int64)
        is_leaf = end == np.arange(arrays.n_nodes) + 1
        before = np.concatenate(([0], np.cumsum(is_leaf)))
        self.leaves = [arrays.labels[i] for i in np.flatnonzero(is_leaf)]
        self.start, self.stop = before[:-1], before[end]
        self.size = self.stop - self.start
        self.parent = np.asarray(arrays.parent, dtype=np.int64)

    def overlap(self, group: set[str]) -> np.ndarray:
        """Per node, how many of `group` are under it."""
        running = np.concatenate(([0], np.cumsum([leaf in group for leaf in self.leaves])))
        return running[self.stop] - running[self.start]

    def members(self, node: int) -> set[str]:
        return set(self.leaves[self.start[node]:self.stop[node]])

    def smallest_holding(self, group: set[str]) -> int:
        holding = np.flatnonzero(self.overlap(group) == len(group))
        return int(holding[np.argmin(self.size[holding])])

    def is_clade(self, group: set[str]) -> bool:
        return int(self.size[self.smallest_holding(group)]) == len(group)

    def best_match(self, group: set[str]) -> tuple[int, float]:
        shared = self.overlap(group)
        jaccard = shared / (len(group) + self.size - shared)
        node = int(np.argmax(jaccard))
        return node, float(jaccard[node])

    def pieces(self, group: set[str]) -> list[int]:
        """Sizes of the largest clades lying wholly inside `group`."""
        whole = self.overlap(group) == self.size
        top = [i for i in np.flatnonzero(whole) if i == 0 or not whole[self.parent[i]]]
        return sorted((int(self.size[i]) for i in top), reverse=True)


def values_by_st(rows: list[dict], column: str, shared: set[str]) -> dict[str, Counter]:
    counts: dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        if row["ST"] in shared:
            counts[row["ST"]][(row[column] or "").strip()] += 1
    return counts


def most_frequent(counts: dict[str, Counter]) -> dict[str, str]:
    # `most_common` keeps insertion order among equals: the export's order.
    return {st: values.most_common(1)[0][0] for st, values in counts.items()}


def is_tie(values: Counter) -> bool:
    top = max(values.values())
    return sum(count == top for count in values.values()) > 1


def with_value(assigned: dict[str, str], value: str) -> set[str]:
    return {st for st, found in assigned.items() if found == value}


def composition(group: set[str], species: dict[str, str]) -> dict[str, int]:
    names = (species.get(st, "(no isolates)") or "(no species)" for st in group)
    return dict(sorted(Counter(names).items(), key=lambda item: (-item[1], item[0])))


def forest_blocks(left: TreeArrays, right: TreeArrays, leaves: list[str]) -> list[list[str]]:
    """rspr's approximate agreement forest with cluster reduction, as leaf labels."""
    token = {label: f"L{k}" for k, label in enumerate(leaves)}
    label_of = {t: label for label, t in token.items()}
    trees = "\n".join(spr._newick(tree, token) for tree in (left, right)) + "\n"
    _, blocks = spr._forest(spr._run(["-approx", "-cc", "-q"], trees, None), "approx")
    return [[label_of[t] for t in block] for block in blocks]


def main() -> None:
    trees = [
        suppress_unary(parse_newick_file(DATASETS / "gen_trees" / name, fast=True))[0]
        for name in ("vibrio-nj-tree.nwk", "vibrio-upgma-tree.nwk")
    ]
    left, right, _ = reconcile(*trees)
    nj, upgma = Clades(left), Clades(right)
    shared = set(nj.leaves)
    with open(DATASETS / "isolated_data" / "vibrio.tsv", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))

    counts = values_by_st(rows, "Species", shared)
    species = most_frequent(counts)
    recorded = most_frequent({
        st: named for st, values in counts.items()
        if (named := Counter({v: n for v, n in values.items() if v}))
    })
    out: dict = {
        "shared_sts": len(shared),
        "sts_with_isolates": len(species),
        "species_ties": sum(is_tie(values) for values in counts.values()),
        "sts": {name: len(with_value(species, name)) for name in (PARA, CHOLERAE)},
        "sts_recorded_species_only": {
            name: len(with_value(recorded, name)) for name in (PARA, CHOLERAE)
        },
    }

    out["best_matches"] = {}
    for name in [PARA, *OTHERS]:
        group = with_value(species, name)
        (a, score_a), (b, score_b) = nj.best_match(group), upgma.best_match(group)
        out["best_matches"][name] = {
            "sts": len(group), "clade": int(nj.size[a]),
            "jaccard_nj": round(score_a, 4), "jaccard_upgma": round(score_b, 4),
            "same_clade_in_both": nj.members(a) == upgma.members(b),
        }
    para_clade = nj.members(nj.best_match(with_value(species, PARA))[0])
    out["parahaemolyticus_clade"] = composition(para_clade, species)

    cholerae = with_value(species, CHOLERAE)
    clade = upgma.members(upgma.smallest_holding(cholerae))
    pieces = nj.pieces(clade)
    out["cholerae"] = {
        "isolates": sum(sum(counts[st].values()) for st in cholerae),
        "upgma_clade": len(clade),
        "upgma_clade_holds": composition(clade, species),
        "smallest_nj_clade_holding_it": int(nj.size[nj.smallest_holding(clade)]),
        "best_nj_similarity": round(nj.best_match(clade)[1], 4),
        "nj_clades": sum(size > 1 for size in pieces),
        "nj_largest_clade": pieces[0],
        "nj_single_sts": pieces.count(1),
        # The same split unrooted: everything else is then a clade.
        "same_bipartition_in_nj": nj.is_clade(shared - clade),
        "outermost_nj_leaves": {
            st: species.get(st, "(no isolates)") or "(no species)" for st in nj.leaves[:5]
        },
    }

    out["hiercc"] = {}
    for level in LEVELS:
        groups: dict[str, set[str]] = defaultdict(set)
        for st, value in most_frequent(values_by_st(rows, level, shared)).items():
            if value:
                groups[value].add(st)
        kept = [group for group in groups.values() if len(group) >= MIN_GROUP]
        found = [(nj.is_clade(group), upgma.is_clade(group)) for group in kept]
        out["hiercc"][level] = {
            "groups": len(kept), "nj": sum(a for a, _ in found),
            "upgma": sum(b for _, b in found), "both": sum(a and b for a, b in found),
        }

    blocks = sorted(forest_blocks(left, right, nj.leaves), key=len, reverse=True)
    sizes = [len(block) for block in blocks]
    large = [size for size in sizes if size >= 10]
    named = [block for block in blocks if len(block) in (sizes[0], 76, 74)]
    out["agreement_forest"] = {
        "components": len(blocks), "single_leaves": sizes.count(1),
        "of_ten_or_more": len(large), "leaves_in_those": sum(large), "largest": sizes[0],
        "described": [
            {"leaves": len(block),
             "species": dict(list(composition(set(block), species).items())[:4])}
            for block in named
        ],
    }

    correspondence = compute_correspondence(left, right)
    out["rf"] = rf.compute(left, right, correspondence).summary["rf"]
    out["mast_size"] = mast.compute(left, right, correspondence).summary["mast_size"]

    text = json.dumps(out, indent=1, ensure_ascii=False)
    print(text)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text + "\n")


if __name__ == "__main__":
    main()
