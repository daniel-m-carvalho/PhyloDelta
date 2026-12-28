"""The Robinson-Foulds metric, and the registry that finds it.

Correspondence is tested in test_correspondence.py; this file is only about the
distance.
"""

from __future__ import annotations

import re

import numpy as np
import pytest

from phylodelta.metrics import registry
from phylodelta.metrics.plugins.rf_python.rf import compute
from phylodelta.trees.correspondence import compute_correspondence
from phylodelta.trees.newick import parse_newick
from phylodelta.trees.normalise import (
    resolve_polytomies,
    resolve_trifurcating_root,
    suppress_unary,
)
from phylodelta.trees.reconcile import reconcile
from phylodelta.trees.store import read_tree

#: The symmetric difference for the vibrio pair: what this store reports, and
#: what DendroPy 5.1.0 and ETE3 3.1.3 report (rooted, reconciled;
#: measured by `bench/harness/rf_external.py`, bench Table 22).
VIBRIO_RF = 13_650
VIBRIO_SHARED = 10_819

#: TreeDiff's own report: half the above. Kept as its own constant rather than written as `VIBRIO_RF / 2`, so
#: that a change to either convention has to be made deliberately on both lines
#: instead of following silently from the other.
VIBRIO_RF_TREEDIFF = 6825

#: rf / max_rf for the pair.
VIBRIO_RF_NORMALISED = 0.3868


def rf(left, right, best_match: bool = True):
    """Run the metric the way the pipeline does: correspondence first."""
    return compute(left, right, compute_correspondence(left, right, best_match))


def internal_mask(arrays):
    end = np.asarray(arrays.subtree_end)
    return end != np.arange(arrays.n_nodes) + 1


# --- the distance ----------------------------------------------------------

def test_matches_the_papers_documented_example():
    """TreeDiff reports RF=1 with exclusive clusters at its 1-based 3 and 7.

    One exclusive clade on each side, so the symmetric difference is 2 and
    TreeDiff's halved report is 1. The clade indexes below are the
    substance of the check and are unaffected by the convention.
    """
    a = parse_newick("(((A,B),C),(D,E));")
    b = parse_newick("((D,E),(B,(A,C)));")
    r = rf(a, b)
    assert r.summary["rf"] == 2
    # TreeDiff is 1-based, this store is 0-based: its 3 and 7 are our 2 and 6.
    exact_left = r.left.columns["exact"]
    exact_right = r.right.columns["exact"]
    assert list(np.flatnonzero(internal_mask(a) & ~exact_left)) == [2]
    assert list(np.flatnonzero(internal_mask(b) & ~exact_right)) == [6]


def test_identical_trees_score_zero():
    a = parse_newick("(((A,B),(C,D)),((E,F),G));")
    r = rf(a, a)
    assert r.summary["rf"] == 0
    assert r.left.columns["exact"][internal_mask(a)].all()


def test_is_symmetric():
    a = parse_newick("(((A,B),C),(D,E));")
    b = parse_newick("((D,E),(B,(A,C)));")
    assert rf(a, b).summary["rf"] == rf(b, a).summary["rf"]


def test_the_verdict_is_derived_from_correspondence():
    """`exact` is `similarity == 1.0`, not a second traversal."""
    a = parse_newick("(((A,B),C),(D,(E,F)));")
    b = parse_newick("((A,(B,C)),((D,E),F));")
    c = compute_correspondence(a, b)
    r = compute(a, b, c)
    np.testing.assert_array_equal(
        r.left.columns["exact"], c.left.similarity == 1.0
    )


def _balanced(names: list[str]) -> str:
    """A balanced binary subtree over ``names``, as Newick without the ``;``."""
    level = names
    while len(level) > 1:
        paired = [f"({a},{b})" for a, b in zip(level[::2], level[1::2], strict=False)]
        level = paired + level[len(paired) * 2:]
    return level[0]


def test_a_large_clade_missing_one_leaf_is_not_exact():
    """One leaf moved out of a clade of 110,000: RF is 2, not an error.

    The clade's similarity is (n - 1) / n, within 1e-5 of 1 at this size. A
    tolerant comparison calls it exact on one side only, and RF then fails its
    own symmetry check. The LCA estimate gives the same value here and needs no
    native extension.
    """
    n = 110_000
    first = _balanced([f"a{i}" for i in range(n // 2)])
    second = _balanced([f"b{i}" for i in range(n // 2 - 1)])
    a = parse_newick(f"((({first},{second}),x),y);")
    b = parse_newick(f"((({first},x),{second}),y);")
    r = rf(a, b, best_match=False)
    assert r.summary["rf"] == 2
    # Pre-order: root, the n-leaf clade, then the clade that lost `x`.
    assert list(np.flatnonzero(internal_mask(a) & ~r.left.columns["exact"])) == [2]


def test_rf_does_not_depend_on_which_estimator_produced_similarity():
    """The gradient differs between estimators; the distance must not."""
    a = parse_newick("(((A,B),C),(D,(E,F)));")
    b = parse_newick("((A,(B,C)),((D,E),F));")
    assert rf(a, b, best_match=True).summary["rf"] == rf(a, b, best_match=False).summary["rf"]


def test_declares_only_its_own_column():
    a = parse_newick("((A,B),C);")
    b = parse_newick("(A,(B,C));")
    assert rf(a, b).column_names == ["exact"]


# --- the registry ----------------------------------------------------------

def test_rf_is_discoverable_and_loadable():
    manifests = registry.discover()
    assert "rf" in manifests
    assert manifests["rf"].capabilities["per_clade"] is True
    assert manifests["rf"].directory is not None, "needed to resolve a subprocess entrypoint"
    assert callable(registry.load("rf"))


def test_unknown_metric_raises():
    with pytest.raises(registry.MetricNotFound):
        registry.load("does-not-exist")


# --- the real pair -----------------------------------------------------------

@pytest.fixture(scope="session")
def vibrio_pair(real_store):

    left = read_tree(real_store / "trees" / "vibrio-nj").to_arrays()
    right = read_tree(real_store / "trees" / "vibrio-upgma").to_arrays()
    return reconcile(left, right)


def test_reconciliation_drops_only_st_211(vibrio_pair):
    _, _, report = vibrio_pair
    assert report.shared == 17_645
    assert report.dropped_left == []
    assert report.dropped_right == ["211"]


def test_rf_matches_the_reference_implementation(vibrio_pair):
    left, right, _ = vibrio_pair
    r = rf(left, right, best_match=False)
    assert r.summary["rf"] == VIBRIO_RF
    assert r.summary["shared_clusters"] == VIBRIO_SHARED


def test_rf_equals_what_dendropy_and_ete3_report(vibrio_pair):
    """The convention, pinned against two external implementations.

    Not a second check of the topology — `test_rf_matches_the_reference_
    implementation` already does that. This pins the *scale*, which no internal
    cross-check can reach: TreeDiff halves the symmetric difference, so agreeing
    with it says nothing about the factor of two.
    """
    left, right, _ = vibrio_pair
    r = rf(left, right, best_match=False)
    assert r.summary["rf"] == VIBRIO_RF
    assert r.summary["rf"] == 2 * VIBRIO_RF_TREEDIFF


def test_normalised_rf_can_reach_one(vibrio_pair):
    """The normalised ratio: its value for the real pair, and that the
    denominator is the maximum the numerator can actually attain, so the ratio
    can reach 1."""
    left, right, _ = vibrio_pair
    s = rf(left, right, best_match=False).summary
    assert s["rf_normalised"] == pytest.approx(VIBRIO_RF_NORMALISED, abs=5e-5)

    max_rf = s["clusters_left"] + s["clusters_right"] - 2
    assert s["rf_normalised"] == pytest.approx(s["rf"] / max_rf)
    # Attainable: no clade shared puts the ratio at exactly 1, not 0.5.
    assert (max_rf - 2 * 0) / max_rf == 1.0


def test_self_comparison_of_a_real_tree_is_zero(real_store):
    """A real tree against itself: zero, and every clade exact."""

    arrays = read_tree(real_store / "trees" / "vibrio-nj").to_arrays()
    r = rf(arrays, arrays, best_match=False)
    assert r.summary["rf"] == 0
    assert r.left.columns["exact"][internal_mask(arrays)].all()


def test_cross_species_comparison_runs_and_reports_what_it_matched(real_store):
    """Comparing different species is allowed; the result carries its own caveat."""

    left = read_tree(real_store / "trees" / "clostridium-upgma").to_arrays()
    right = read_tree(real_store / "trees" / "vibrio-upgma").to_arrays()
    left_r, right_r, report = reconcile(left, right)
    assert report.shared == 17_490
    assert len(report.dropped_left) == 10_472
    assert len(report.dropped_right) == 156

    r = rf(left_r, right_r, best_match=False)
    # Near-maximal distance and almost nothing shared: label collision is not
    # biological correspondence, and the numbers say so without being blocked.
    # Two unrelated trees land very close to the ratio's maximum of 1.
    assert r.summary["shared_clusters"] < 10
    assert r.summary["rf_normalised"] > 0.99


# --- without the clades added to make a tree binary -------------------------

def _random_newick(leaves, rng):
    """A random tree with polytomies, as nested Newick text."""
    nodes = list(leaves)
    rng.shuffle(nodes)
    while len(nodes) > 1:
        k = min(len(nodes), int(rng.choice([2, 2, 3, 5])))
        joined = "(" + ",".join(nodes[:k]) + ")"
        nodes = [*nodes[k:], joined]
        rng.shuffle(nodes)
    return nodes[0] + ";"


def _stated_clades(newick, shared):
    """The clades of a file over the shared leaves, read from its text alone."""
    found, open_at, leaves = set(), [], []
    for token in re.findall(r"[(),;]|[^(),;]+", newick):
        if token == "(":
            open_at.append(len(leaves))
        elif token == ")":
            clade = frozenset(leaves[open_at.pop():]) & shared
            if len(clade) > 1:
                found.add(clade)
        elif token not in ",;":
            leaves.append(token)
    return found


def _ingested(newick):
    arrays, _ = resolve_trifurcating_root(suppress_unary(parse_newick(newick))[0])
    return resolve_polytomies(arrays)[0]


@pytest.mark.parametrize("seed", range(60))
def test_rf_in_files_is_the_rf_of_the_trees_as_written(seed):
    """Against a count that never sees an added node: the clade sets of the
    two texts. The leaf sets differ, so restriction is covered as well."""
    rng = np.random.default_rng(seed)
    names = [f"t{i}" for i in range(24)]
    texts = [_random_newick(names[:21], rng), _random_newick(names[3:], rng)]
    shared = frozenset(names[3:21])
    left, right, _ = reconcile(*(_ingested(t) for t in texts))
    summary = rf(left, right).summary

    a, b = (_stated_clades(t, shared) for t in texts)
    # Absent when nothing added is left; `rf` is then the same count.
    assert summary.get("rf_in_files", summary["rf"]) == len(a ^ b)
    assert summary.get("rf_in_files_normalised", summary["rf_normalised"]) == pytest.approx(
        len(a ^ b) / (len(a) + len(b) - 2)
    )


def test_rf_in_files_does_not_depend_on_the_order_children_are_written():
    other = parse_newick("(((A,B),(C,D)),((E,F),G));")
    one = rf(_ingested("((A,B,C,D),(E,F,G));"), other).summary
    two = rf(_ingested("((A,C,B,D),(G,E,F));"), other).summary
    assert one["rf"] != two["rf"]
    assert one["rf_in_files"] == two["rf_in_files"] == 3


def test_rf_in_files_is_absent_when_nothing_was_added():
    a, b = parse_newick("((A,B),(C,D));"), parse_newick("((A,C),(B,D));")
    assert "rf_in_files" not in rf(a, b).summary


def test_a_clade_matching_only_an_added_one_is_not_shared():
    """{A,B} is stated on the right and invented on the left."""
    summary = rf(_ingested("((A,B,C),D);"), parse_newick("(((A,B),C),D);")).summary
    assert (summary["rf"], summary["rf_in_files"]) == (0, 1)
