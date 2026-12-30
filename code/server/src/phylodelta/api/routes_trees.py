"""Tree metadata and slicing.

The client asks for a subtree at a leaf budget it can afford to draw, and
receives only that. Nodes it would have discarded after downloading are never
sent.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query

from ..trees import registry
from ..trees.summarise import KeepTrace, count_leaves, flatten
from .routes_comparisons import values_at
from . import errors
from .access import tree_or_404
from .identity import current_owner
from .routes_meta import API_PREFIX
from .schemas import (
    KeptNode, NodeContext, NodeMatch, NodeSearch, SliceNodes, TreeDetail, TreeSlice,
)
from .access import pair_or_404 as access_pair
from .slicing import (
    ORDER_DESCRIPTION,
    SOURCE_DESCRIPTION,
    Order,
    Source,
    side_of,
    summariser_for,
)

router = APIRouter(prefix=f"{API_PREFIX}/trees", tags=["trees"])

#: Guard-rail, not a recommendation. A browser drawing more tips than this is
#: already past the point the slicing exists to avoid; the cap stops one request
#: from materialising an entire 500k-leaf tree.
MAX_BUDGET = 50_000

#: A list a person reads, not an export. Past this the query is too short to
#: mean anything, and `total` already says how many there are.
MAX_SEARCH_RESULTS = 200


@router.get("/{tree_id}", response_model=TreeDetail, summary="One tree's header")
def tree_detail(
    tree_id: str = Path(examples=["vibrio-upgma"]),
    owner: str = Depends(current_owner),
) -> TreeDetail:
    meta = tree_or_404(owner, tree_id).meta
    return TreeDetail(
        id=meta.id, species=meta.species, method=meta.method,
        n_nodes=meta.n_nodes, n_leaves=meta.n_leaves, max_depth=meta.max_depth,
        source=meta.source, suppressed_unary=meta.suppressed_unary,
        resolved_root=meta.resolved_root, polytomies=meta.polytomies,
        largest_polytomy=meta.largest_polytomy, added_nodes=meta.added_nodes,
        created=meta.created,
    )


@router.get(
    "/{tree_id}/ancestor",
    response_model=NodeContext,
    summary="The nearest ancestor big enough to be worth showing",
)
def tree_ancestor(
    tree_id: str = Path(examples=["vibrio-upgma"]),
    node: int = Query(ge=0, description="Stored node id to start from."),
    min_leaves: int = Query(
        20, ge=1, le=MAX_BUDGET, description="Smallest subtree worth rooting a view at."
    ),
    owner: str = Depends(current_owner),
) -> NodeContext:
    """Climb from `node` to an ancestor-or-self worth rooting a view at.

    Answers one question the client cannot: it holds the other tree only as
    the slice it asked for, so a node outside that slice has no known ancestors
    there. Without this, "find this leaf in the other tree" would root a panel
    at a single tip.

    There is deliberately **no ceiling**: on ladder-shaped subtrees the smallest
    ancestor meeting the floor can be a large part of the tree, but stopping
    early leaves jumps on subtrees too small to show where the leaf sits. Keeping
    the target drawn is `keep`'s job on the slice, so the climb is free to go
    as wide as the floor requires.

    **`keep` holds at any subtree size, not at any budget.** It works by sending
    the branch that contains the node first, which costs nothing while there is
    budget left to send — but the per-child allotment still has to reach 2 for a
    subtree to be expanded rather than drawn as a wedge, and down a deep path from
    a distant root it does not. Within the ancestor this endpoint picks it is
    reliable; across the whole tree it is best-effort.

    Walks the memory-mapped parent column, so it reads a handful of integers
    rather than materialising the tree.
    """
    reader = tree_or_404(owner, tree_id)
    if node >= reader.meta.n_nodes:
        raise errors.not_found(
            "node_out_of_range",
            f"Node {node} is outside {tree_id!r}, which has "
            f"{reader.meta.n_nodes:,} nodes (0..{reader.meta.n_nodes - 1}).",
            "Node ids come from a slice's nodes.id, not from the source file.",
        )
    return climb(reader, node, min_leaves)


def climb(reader, node: int, min_leaves: int) -> NodeContext:
    """The nearest ancestor-or-self of ``node`` with at least ``min_leaves``.

    Shared by ``/ancestor`` and by ``/slice?around=``, so a jump made in one
    request widens to exactly the node the two-request jump did.
    """
    nodes = reader.meta.n_nodes
    at, climbed = node, 0
    while reader.leaf_count_of(at) < min_leaves:
        parent = reader.parent_of(at)
        # The parent column is UNSIGNED, so the root's "-1" arrives as
        # 4,294,967,295 and a `parent < 0` test would never fire. Anything
        # outside the tree means there is nowhere further to go.
        if not 0 <= parent < nodes or parent == at:
            return NodeContext(
                node=at, leaves=reader.leaf_count_of(at), climbed=climbed, reached_root=True
            )
        at, climbed = parent, climbed + 1

    return NodeContext(
        node=at, leaves=reader.leaf_count_of(at), climbed=climbed, reached_root=False
    )


@router.get(
    "/{tree_id}/search",
    response_model=NodeSearch,
    summary="Nodes whose label is, or starts with, a name",
)
def tree_search(
    tree_id: str = Path(examples=["vibrio-upgma"]),
    q: str = Query(
        description="A label as drawn on screen — in these trees, a sequence type.",
        examples=["1203"],
    ),
    limit: int = Query(20, ge=1, le=MAX_SEARCH_RESULTS, description="Most matches to return."),
    owner: str = Depends(current_owner),
) -> NodeSearch:
    """Find nodes by label, in this tree only.

    Here because the client cannot: it holds the tree as one slice, so a name
    behind a wedge is not there to find. Matches every node with a real label,
    internal ones included — a tree may put a sequence type on an ancestor —
    and never an unnamed one.

    No match is a 200 with `total: 0`, not a 404. The tree exists and was
    searched; that the name is not in it is the answer, and for a comparison it
    is the useful one.
    """
    reader = tree_or_404(owner, tree_id)
    if not q.strip():
        # Refused rather than answered with nothing: "no node is called that"
        # would be a claim about the tree made from a query that asked nothing.
        raise errors.unprocessable(
            "empty_query",
            "The search is empty.",
            "Pass the label to look for as `q`, e.g. ?q=1203.",
        )
    found = registry.label_index(tree_id).search(q, limit)
    return NodeSearch(
        tree=tree_id,
        query=q,
        total=found.total,
        exact=found.exact,
        matches=[
            NodeMatch(
                node=m.node,
                label=reader.label(m.node),
                exact=m.exact,
                leaf=reader.is_leaf(m.node),
                leaves=reader.leaf_count_of(m.node),
            )
            for m in found.matches
        ],
    )


@router.get(
    "/{tree_id}/slice",
    response_model=TreeSlice,
    summary="A subtree summarised to a leaf budget",
)
def tree_slice(
    tree_id: str = Path(examples=["vibrio-upgma"]),
    root: int | None = Query(
        None, ge=0, description="Stored node id to root the slice at. Default: the tree's root."
    ),
    budget: int = Query(
        500, ge=1, le=MAX_BUDGET, description="Maximum tips to return."
    ),
    compare: str | None = Query(
        None,
        description=(
            "A pair id. Returns this tree's comparison values alongside the "
            "topology, aligned index for index, in one round trip."
        ),
        examples=["vibrio-nj__vibrio-upgma"],
    ),
    metric: str = Query("rf", description="Only meaningful with `compare`."),
    order: Order = Query("size", description=ORDER_DESCRIPTION),
    correspondence: Source = Query(
        "shared", description=SOURCE_DESCRIPTION + " Only meaningful with `compare`."
    ),
    keep: int | None = Query(
        None,
        ge=0,
        description=(
            "A node that must be drawn as itself rather than summarised into a "
            "wedge. For arriving from `/ancestor`: the view is widened to "
            "something readable, and this keeps the node that was asked about "
            "visible inside it. Ignored when outside the sliced subtree. "
            "Best-effort: reaching it spends one tip per sibling passed on the "
            "way down, so a node deeper than `budget` stays behind a wedge — "
            "a limit, not a failure, and leaves are conserved either way."
        ),
    ),
    around: int | None = Query(
        None,
        ge=0,
        description=(
            "A node to show in context, in one request: the slice is rooted at "
            "its nearest ancestor with at least `min_leaves` leaves — the one "
            "`/ancestor` would choose — with this node kept drawn. The chosen "
            "root comes back as `root`. Replaces `root` and `keep`, so neither "
            "may be given with it."
        ),
    ),
    min_leaves: int = Query(
        20, ge=1, le=MAX_BUDGET, description="Only with `around`: the smallest context worth rooting at."
    ),
    owner: str = Depends(current_owner),
) -> TreeSlice:
    reader = tree_or_404(owner, tree_id)
    if around is not None:
        # One request where a jump would take two (`/ancestor`, then this):
        # on a poor connection the round trips are the whole cost.
        if root is not None or keep is not None:
            raise errors.unprocessable(
                "around_with_root_or_keep",
                "`around` chooses the root and the kept node itself, so it cannot be "
                "combined with `root` or `keep`.",
                "Pass `around` alone, or `root` and `keep` as before.",
            )
        if around >= reader.meta.n_nodes:
            raise errors.not_found(
                "node_out_of_range",
                f"around={around} is outside {tree_id!r}, which has "
                f"{reader.meta.n_nodes:,} nodes (0..{reader.meta.n_nodes - 1}).",
                "Node ids come from a slice's nodes.id, not from the source file.",
            )
        root = climb(reader, around, min_leaves).node
        keep = around
    if root is None:
        root = 0
    if root >= reader.meta.n_nodes:
        raise errors.not_found(
            "node_out_of_range",
            f"Node {root} is outside {tree_id!r}, which has "
            f"{reader.meta.n_nodes:,} nodes (0..{reader.meta.n_nodes - 1}).",
            "Node ids come from a slice's nodes.id, not from the source file.",
        )

    if keep is not None and keep >= reader.meta.n_nodes:
        # Refused, not ignored. A `keep` that is merely outside the requested
        # root is legitimate — a client can race a navigation — and comes back
        # as `kept: null`. An id the tree does not have at all is a different
        # thing: it cannot become valid, and swallowing it would answer a
        # question nobody asked with a slice that looks fine.
        raise errors.not_found(
            "node_out_of_range",
            f"keep={keep} is outside {tree_id!r}, which has "
            f"{reader.meta.n_nodes:,} nodes (0..{reader.meta.n_nodes - 1}).",
            "Node ids come from a slice's nodes.id, not from the source file.",
        )

    pair = access_pair(owner, compare, metric) if compare is not None else None
    summariser = summariser_for(reader, tree_id, order, pair, metric, correspondence)
    trace = KeepTrace()
    node = summariser.summarise(root, budget, keep=keep, trace=trace)
    if node is None:  # unreachable while budget >= 1, but do not serve a lie
        raise errors.ApiError(
            500, "empty_slice", "Summarisation produced nothing."
        )

    flat = flatten(node)
    displayed = count_leaves(node)

    comparison = None
    if pair is not None:
        # Built from the same `flat["id"]` this response carries, so the two are
        # aligned by construction rather than by re-running anything.
        comparison = values_at(
            owner, pair.meta.pair_id, side_of(pair, tree_id), flat["id"], pair,
            correspondence,
        )

    hidden = sum(
        count for count, cut in zip(flat["true_leaf_count"], flat["truncated"], strict=True) if cut
    )
    return TreeSlice(
        tree=tree_id,
        root=root,
        budget=budget,
        kept=(
            KeptNode(node=trace.drawn_as, exact=trace.exact, label=reader.label(keep))
            if trace.drawn_as is not None
            else None
        ),
        displayed_leaves=displayed,
        hidden_leaves=hidden,
        total_leaves=int(reader.leaf_count[root]),
        nodes=SliceNodes(
            **flat,
            added=None if (mask := reader.added()) is None else [bool(mask[i]) for i in flat["id"]],
        ),
        comparison=comparison,
    )
