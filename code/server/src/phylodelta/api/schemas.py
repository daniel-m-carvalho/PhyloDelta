"""The wire contract.

These models *are* the API. FastAPI generates the OpenAPI document from them, so
this file is what gets handed to whoever writes the frontend.

Two conventions run through all of it:

* **Node identity is the pre-order index**, an integer, never a clade-derived
  key: a root's clade key can be tens of KB, and a key derived from clade
  membership does not match on a pruned tree, which is what the client always
  displays.
* **Payloads are positional.** Parallel arrays in one agreed order, never
  ``{key: value}`` objects: alignment removes the keys and compresses far
  better.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = Field(examples=["ok"])
    version: str = Field(
        description="The PhyloDelta release this server runs: the repository's VERSION.",
        examples=["0.1.0"],
    )
    api_version: str = Field(
        description="The version of this API's contract, which a release leaves alone unless the contract changes.",
        examples=["1.0.0"],
    )
    store_ready: bool = Field(description="False until the precompute CLI has been run.")
    queue: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "How many comparisons sit in each status. Pending work with "
            "nothing running usually means no worker is attached."
        ),
        examples=[{"pending": 2, "running": 1, "ready": 40, "failed": 0}],
    )


class TreeSummary(BaseModel):
    """A tree's header — everything except the node columns themselves."""

    id: str = Field(examples=["vibrio-upgma"])
    display_name: str = Field(
        "",
        description=(
            "What to call the tree: the uploaded file's name without its "
            "extension, or species and method for the catalogue. The id is "
            "an opaque handle for URLs, not something to show a person."
        ),
        examples=["aureus-rapidnj-tree", "vibrio upgma"],
    )
    species: str = Field(examples=["vibrio"])
    method: str = Field(examples=["upgma", "nj"])
    n_nodes: int
    n_leaves: int
    max_depth: int = Field(
        description=(
            "Deepest node, in edges from the root. Far larger than a balanced "
            "tree of the same size: 443 for vibrio UPGMA against ~15 balanced. "
            "This is why fixed-depth chunking was rejected."
        )
    )
    resolved_root: bool = Field(
        False,
        description=(
            "The source tree had three children at its root -- the unrooted "
            "form neighbour-joining tools write -- and was made binary by "
            "joining two of them under a new zero-length branch. That branch is "
            "not in the source file."
        ),
    )
    polytomies: int = Field(
        0,
        description=(
            "Polytomies resolved at ingest, with the uploader's agreement, by "
            "pairing each one's children in file order under zero-length "
            "branches. Differences inside them are arbitrary."
        ),
    )
    largest_polytomy: int = Field(0, description="The most children any of them had.")
    added_nodes: int = Field(
        0,
        description=(
            "Nodes resolving them added, which are branches not in the source "
            "file. Slices mark them, and the node added for `resolved_root`, in `added`."
        ),
    )


class PairSummary(BaseModel):
    """A comparable pair of trees, and the evidence for that comparability.

    Any two trees sharing leaf labels can be compared; whether the comparison
    *means* anything is a judgement for the person making it, so this reports
    what the matching was based on instead of deciding for them.
    """

    id: str = Field(examples=["vibrio-upgma__vibrio-nj"])
    #: The name the uploader gave the comparison, or "<left> vs <right>" by
    #: default.
    display_name: str = ""
    left: str
    right: str
    #: The species of both trees when they agree, otherwise "left/right".
    #: Empty when neither tree declared one.
    species: str
    #: Null when either tree did not declare a species. Not `true`: "we did not
    #: check" must not read as "we checked and they match", since identical
    #: labels across species are a coincidence.
    same_species: bool | None = True
    #: pending | running | ready | failed. A pair appears here as soon as it is
    #: uploaded, so a client can show it before it has been computed; only a
    #: `ready` pair can be read from the comparison endpoints.
    status: str = "ready"
    #: How the two label spaces were related. "identity" means leaf labels were
    #: compared as strings.
    label_match: str = "identity"
    shared_leaves: int = 0
    #: Shared leaves as a fraction of the smaller tree.
    shared_fraction: float = 0.0
    #: Set when the matching is suspect and the client should say so. Sequence
    #: types are numbered per species, so a vibrio and a clostridium tree
    #: overlap on ~99% of labels while sharing no actual organism.
    caution: str | None = None
    #: Every metric computed for this pair of trees. The listing itself has one
    #: entry per metric, named in `metric`.
    metrics: list[str] = Field(default_factory=list)
    metric: str = Field(
        "",
        description=(
            "The metric this entry is the comparison by (§8.7). A pair computed "
            "with several metrics is listed once for each: one comparison is one "
            "metric, read and coloured as that metric declares."
        ),
    )
    error: str | None = Field(
        None,
        description=(
            "Why this comparison could not be made: the job's failure, or this "
            "metric's when the pair was computed but the metric declined."
        ),
    )
    rerooted_from: str | None = Field(
        None, description="The comparison this one re-roots, when a re-root made it (§22)."
    )
    superseded_by: str | None = Field(
        None, description="The re-rooted comparison made from this one, once ready (§22)."
    )


class IsolateSummary(BaseModel):
    """One species' isolate metadata store."""

    species: str
    n_rows: int
    keys: list[str]


class DatasetsResponse(BaseModel):
    """Everything the frontend needs to populate its dataset pickers."""

    trees: list[TreeSummary]
    pairs: list[PairSummary]
    isolates: list[IsolateSummary]


class ColumnDescription(BaseModel):
    """A per-node column a metric produces, described well enough to render.

    The server states no colours; `semantics` says what the values *are*
    and `render` is a hint about what a client might reasonably do with them.
    """

    name: str = Field(examples=["exact"])
    dtype: str = Field(examples=["uint8", "float32"])
    semantics: str = Field(
        description="boolean | ratio | count | index | number — how to read the values.",
        examples=["boolean"],
    )
    label: str = ""
    description: str = ""
    render: str = Field(
        "value",
        description="gradient | overlay | value | link — a suggestion, not an instruction.",
    )


class ScalarDescription(BaseModel):
    key: str = Field(examples=["rf"])
    label: str = ""
    description: str = ""


class MetricOutputsDescription(BaseModel):
    """What a metric produces.

    An empty `columns` list is meaningful: the metric contributes a number and
    nothing per node. It is still fully usable — branch and leaf colouring come
    from the pair's correspondence, not from the metric.
    """

    summary: list[ScalarDescription] = Field(
        default_factory=list,
        description=(
            "Labelled summary scalars. Not exhaustive: `summary` on a result is "
            "free-form, and a metric may report numbers it did not declare."
        ),
    )
    columns: list[ColumnDescription] = Field(default_factory=list)


class PresentationDescription(BaseModel):
    """One way a metric's result colours the trees."""

    name: str
    label: str
    kind: str = Field(
        description=(
            "`gradient`: each branch by the comparison's `similarity`. "
            "`categories`: each leaf by `columns`, disjoint counts that are 0 or 1 at a "
            "leaf — `categories[0]` names a leaf in none, `categories[i]` one in "
            "`columns[i-1]` — and a wedge by how many of its leaves are in each."
        )
    )
    description: str = ""
    #: The first of `columns`, kept for clients that read one.
    column: str = ""
    columns: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    min_leaves: int = Field(
        1,
        description=(
            "`gradient` only: a branch with fewer leaves below it has nothing to score — a leaf "
            "always matches itself — and is drawn as such, not on the ramp."
        ),
    )
    legend: list[str] = Field(
        default_factory=list,
        description=(
            "`gradient` only: the colour bar's two end labels, low end first, in the "
            "metric's words. Empty means the client chooses its own."
        ),
    )


class HeadlineDescription(BaseModel):
    key: str
    of: str = ""
    #: Set when the number is a range, `key` to `to`.
    to: str = ""


class MetricReference(BaseModel):
    """Where a metric's implementation comes from."""

    citation: str = Field(examples=["Branco, A.P.; Vaz, C.; Francisco, A.P. Computing RF Tree Distance over Succinct Representations. Algorithms 2024, 17, 15."])
    doi: str = ""
    url: str = Field("", description="https://doi.org/<doi>, or empty when there is no DOI.")


class MetricSummary(BaseModel):
    """A registered comparison metric and what it can do.

    ``capabilities`` is declared by the plugin's manifest so the frontend can
    enable or grey out controls without probing the backend.
    """

    name: str = Field(examples=["rf"])
    title: str = Field(examples=["Robinson-Foulds"])
    description: str = ""
    kind: str = Field(description="How it is invoked: 'python' in-process, or 'subprocess'.")
    available: bool = Field(
        True,
        description=(
            "Whether this metric can run here now. False when it is a "
            "subprocess metric whose binary has not been built — it is still "
            "listed, because it exists and is configured, but offering it to a "
            "user would only produce an error."
        ),
    )
    version: str = "1"
    capabilities: dict[str, bool] = Field(default_factory=dict)
    reference: MetricReference | None = Field(
        None, description="Where its implementation comes from (§8.9); null when none is given."
    )
    outputs: MetricOutputsDescription = Field(
        default_factory=MetricOutputsDescription,
        description="What this metric contributes, beyond the shared correspondence.",
    )
    presentations: list[PresentationDescription] = Field(
        default_factory=list,
        description=(
            "The ways this metric's result can colour the trees, in the order to "
            "offer them; never empty (§8.7). A client offers these and no others "
            "for a comparison computed with it."
        ),
    )
    headline: HeadlineDescription | None = Field(
        None,
        description="The summary scalar to show as its number, and what it is out of.",
    )
    correspondence: str = Field(
        "jaccard",
        description=(
            "What colours this metric's view and links its two panels (§8.6). "
            "`jaccard`: the pair's shared correspondence. `self`: the metric's own, "
            "served with `correspondence=metric`; its `similarity` column in "
            "`outputs` says what the score means, for a legend."
        ),
    )


class TreeDetail(TreeSummary):
    """One tree's full header."""

    source: str = Field(description="The dataset file it was ingested from.")
    suppressed_unary: int = Field(
        0,
        description=(
            "Unary internal nodes removed when the tree was canonicalised. "
            "Non-zero means stored node ids are this server's canonical "
            "numbering, not offsets into the source file."
        ),
    )
    created: str = ""


class NodeContext(BaseModel):
    """An ancestor wide enough to be worth looking at.

    Exists because "show me this node in the other tree" and "show me something
    I can read" are different requests. A client holding one tree as a slice
    knows nothing about another tree's ancestors, so it cannot widen a target
    itself; this answers that one question without sending topology.
    """

    node: int = Field(description="The ancestor-or-self that was chosen.")
    leaves: int = Field(description="Leaves in its subtree.")
    climbed: int = Field(
        description="Levels walked up from the node asked about. 0 means it already qualified."
    )
    reached_root: bool = Field(
        description=(
            "True when the climb stopped at the tree root without meeting "
            "`min_leaves` — the answer is the widest there is, not a match."
        )
    )


class NodeMatch(BaseModel):
    """One node whose label matched a search."""

    node: int = Field(description="Stored node id — what `/ancestor` and `?keep=` take.")
    label: str = Field(description="The label as stored, not as typed.")
    exact: bool = Field(description="The label is the query, ignoring case; otherwise it starts with it.")
    leaf: bool = Field(
        description="False for a named internal node: a tree may label an ancestor, e.g. with an ST."
    )
    leaves: int = Field(description="Leaves in its subtree; 1 for a leaf.")


class NodeSearch(BaseModel):
    """Nodes of one tree found by label.

    Per tree, not per pair: a name can be in one tree of a comparison and not
    the other, and an empty `matches` here is how a client learns which.
    """

    tree: str
    query: str = Field(description="As sent, before trimming and case-folding.")
    total: int = Field(description="Every match, of which `matches` is the first `limit`.")
    exact: int = Field(description="Of `total`, how many are the query exactly.")
    matches: list[NodeMatch] = Field(
        description="Exact matches first, then those starting with the query, shortest first."
    )


class SliceNodes(BaseModel):
    """A summarised subtree as parallel arrays, in pre-order.

    Positional, not keyed: entry *k* of every array describes the same
    node. Comparison values for the same slice arrive in this same order, so the
    client pairs them up by index without a lookup.
    """

    id: list[int] = Field(
        description=(
            "Pre-order index in the STORED tree. The join key for everything "
            "else: comparison values, metadata, and a follow-up request to "
            "expand this node."
        )
    )
    parent: list[int] = Field(
        description="Index into THESE arrays, or -1 at the slice root. Not a stored id."
    )
    label: list[str]
    branch_len: list[float | None] = Field(
        description="null where the source Newick gave no length."
    )
    added: list[bool] | None = Field(
        None,
        description=(
            "True where this server added the node to make the tree binary, "
            "so it is not in the source file. Absent when the tree has none."
        ),
    )
    true_leaf_count: list[int] = Field(
        description=(
            "Leaves beneath this node in the FULL tree — not the number "
            "returned beneath it here. This is what sizes a collapsed wedge "
            "and says how much is hidden behind it."
        )
    )
    truncated: list[bool] = Field(
        description=(
            "True where this tip stands for a subtree that was not expanded. "
            "Its true_leaf_count is how many leaves it represents, and it is "
            "the node to request next to expand it."
        )
    )


class KeptNode(BaseModel):
    """What became of the node `?keep=` asked to have drawn.

    `keep` is best-effort. It sends the branch containing the node first, which
    costs nothing while budget remains, but a subtree still needs an allotment of
    two to be expanded rather than drawn as a wedge, and down a deep path from a
    distant root it does not get one.

    When it is not honoured the caller still needs somewhere to point, which is
    what `node` is for. A client marking a leaf it asked to find can mark the
    wedge that contains it instead, and say so, rather than naming a node with
    nothing on screen to show for it.
    """

    node: int = Field(
        description=(
            "The returned node standing in for the requested one: the node "
            "itself where it was drawn, otherwise the wedge containing it."
        )
    )
    exact: bool = Field(
        description=(
            "True when `node` IS the node asked for. False when it is an "
            "ancestor wedge standing in for it — the case worth telling the "
            "user about. A kept node drawn as its own wedge is still exact."
        )
    )
    label: str = Field(
        description=(
            "The label of the node asked for, not of `node`. Where it was not "
            "drawn the slice has no other record of its name, and a client "
            "saying \"found inside this subtree\" needs to say found *what*."
        )
    )


class TreeSlice(BaseModel):
    """A subtree reduced to a leaf budget, largest subtrees first."""

    tree: str
    root: int = Field(description="Stored node id this slice is rooted at.")
    budget: int
    displayed_leaves: int = Field(description="Tips returned; never exceeds budget.")
    hidden_leaves: int = Field(
        description="Leaves represented by wedges rather than shown individually."
    )
    total_leaves: int = Field(
        description=(
            "Leaves under this root in the full tree. Always equals "
            "displayed_leaves - (wedge count) + hidden_leaves: a slice defers, "
            "it never discards."
        )
    )
    kept: "KeptNode | None" = Field(
        None,
        description=(
            "Present when ?keep=<node> was given and that node lies inside this "
            "root. Says which returned node stands in for it, which the client "
            "cannot work out for itself: a wedge's subtree is not in the "
            "response, so there is nothing to test containment against."
        ),
    )
    nodes: SliceNodes
    comparison: "ComparisonValues | None" = Field(
        None,
        description=(
            "Present when ?compare=<pair> was given. Aligned to `nodes` index "
            "for index, from the same summarisation — so no second request and "
            "no join is needed."
        ),
    )


class ComparisonSummary(BaseModel):
    """A computed comparison: the scalars, and what it was computed over."""

    pair: str = Field(examples=["vibrio-nj__vibrio-upgma"])
    metric: str = Field(examples=["rf"])
    left: str
    right: str
    summary: dict[str, float | int | str] = Field(
        description=(
            "Metric-specific scalars, e.g. rf, rf_normalised, shared_clusters. "
            "Free-form because metrics differ; render generically. `rf` is the "
            "full symmetric difference of the rooted branch sets, as DendroPy "
            "and ETE3 report it; `rf_normalised` divides it by the maximum for "
            "these two trees, so 1 means no branch in common. The `rf-treediff` "
            "metric reports half of `rf`, which is TreeDiff's own convention. "
            "`rf_in_files` and `rf_in_files_normalised` are present only when "
            "nodes were added to make a tree binary: the same distance over the "
            "branches the two files state, leaving the added ones out."
        )
    )
    shared_leaves: int
    dropped_from_left: list[str] = Field(
        description="Leaf labels present only in the left tree, so excluded from the metric."
    )
    dropped_from_right: list[str] = Field(default_factory=list)
    #: Null when either tree did not declare a species — "not checked", which
    #: must not be reported as "checked and matching".
    same_species: bool | None = True
    build: dict = Field(
        default_factory=dict,
        description=(
            "How this comparison was produced, recorded by the process that "
            "produced it. Currently `threads`: the resolved thread count the "
            "correspondence search actually used, not the configured setting. "
            "Served so a measurement can state its own provenance instead of "
            "relying on whoever launched it having set what they meant to — a "
            "benchmark once recorded a build as 2-threaded that had run with "
            "one. Empty for pairs built before this was recorded."
        ),
        examples=[{"threads": 2}],
    )
    caution: str | None = Field(
        None,
        description=(
            "Present when the leaf matching is suspect — e.g. a cross-species "
            "pair, where sequence types collide without sharing organisms."
        ),
    )
    values: "ComparisonValues | None" = Field(
        None,
        description=(
            "Whole-tree per-node values, only when include_values=true. This is "
            "one entry per node of the full tree and is large; slices are the "
            "intended way to read values."
        ),
    )


class ComparisonValues(BaseModel):
    """Per-node comparison values, positional.

    Entry *k* describes the node at entry *k* of the accompanying topology. The
    ``id`` array is included so alignment can be checked rather than assumed.

    Two sources are composed here. ``similarity`` and ``corresponds`` come from
    the pair's **correspondence** and are present for every comparison. The rest
    are the **metric's own** columns, and a metric may contribute none — a
    geodesic distance is a single number over branch lengths with no per-clade
    meaning, and is perfectly usable: the colouring never depended on it.
    """

    id: list[int] = Field(description="Stored node ids, matching the slice's nodes.id.")
    correspondence: str = Field(
        "jaccard",
        description=(
            "Which correspondence `similarity` and `corresponds` come from: "
            "`jaccard`, the pair's shared best-corresponding-node search, or the "
            "name of the metric whose own correspondence was asked for with "
            "`correspondence=metric` (GET /api/metrics says which metrics have one)."
        ),
    )
    similarity: list[float | None] = Field(
        description=(
            "How alike this node is to its counterpart in the other tree, 0..1, "
            "as the correspondence named in `correspondence` measures it. For "
            "`jaccard`, the overlap with the best corresponding node. "
            "null where the node has no counterpart — it exists only in this "
            "tree, or was excluded when the leaf sets were reconciled. "
            "Drives the branch colour gradient."
        )
    )
    corresponds: list[int | None] = Field(
        description=(
            "Stored node id of the counterpart in the OTHER tree, or null if "
            "there is none. For a leaf, null means it is unique to this tree — "
            "which is what an equal/different leaf colouring keys off."
        )
    )
    exact: list[bool] = Field(
        default_factory=list,
        description=(
            "Robinson-Foulds' verdict: is this branch present in the other tree "
            "identically? Empty for a metric that does not define one. It is "
            "binary by nature and saturates on large ones, so it suits a "
            "filter or overlay rather than a colour scale — use `similarity` "
            "for that."
        ),
    )
    columns: dict[str, list] = Field(
        default_factory=dict,
        description=(
            "Any further per-node columns this metric declared, by name. "
            "GET /api/metrics describes what a given metric produces, so a "
            "client can render a column it has not seen before."
        ),
    )


class ComparisonSlice(BaseModel):
    """Comparison values for one tree of a pair, aligned to a tree slice."""

    pair: str
    metric: str
    tree: str = Field(description="Which tree of the pair these values describe.")
    other_tree: str = Field(description="The tree that `corresponds` points into.")
    root: int
    budget: int
    nodes: ComparisonValues


class FacetSummary(BaseModel):
    """One queryable isolate column."""

    name: str = Field(examples=["Country"])
    n_distinct: int
    n_missing: int = Field(description="Isolates with no value for this key.")
    segmentable: bool = Field(
        description=(
            "A hint, not a restriction: true when the value count is small "
            "enough to colour and put in a legend. Wide keys can still filter."
        )
    )


class IsolateKeys(BaseModel):
    species: str
    n_isolates: int
    n_sequence_types: int = Field(
        description=(
            "Distinct values of the key column with at least one isolate. "
            "The join to tree leaves."
        )
    )
    key_column: str = Field(
        "ST", description="The column whose values name tree leaves (§15.6)."
    )
    source: str
    facets: list[FacetSummary]


class ValueCount(BaseModel):
    value: str | None = Field(
        description="null for isolates with no value for this key — a real state, not a zero count."
    )
    count: int


class FacetValues(BaseModel):
    key: str
    values: list[ValueCount] = Field(description="Commonest first; blanks last.")


class CompositionRequest(BaseModel):
    """What to count, for which leaves.

    One key segments and colours; the rest filter. Filters combine with AND
    across keys and OR within a key.
    """

    leaves: list[str] = Field(
        description="Leaf labels (sequence types) — normally a slice's visible leaves.",
        examples=[["1", "2", "3"]],
    )
    segment_by: str = Field(examples=["Continent"])
    filter: dict[str, list[str]] = Field(
        default_factory=dict,
        examples=[{"Source Niche": ["Human"], "Country": ["Bangladesh", "India"]}],
    )


class LeafCompositionOut(BaseModel):
    leaf: str
    total: int = Field(description="Isolates for this leaf that passed every filter.")
    available: int = Field(
        description=(
            "Isolates for this leaf before filtering. total == 0 < available "
            "means everything was filtered out; available == 0 means the leaf "
            "has no isolate data at all, which is true of 3.9% of vibrio "
            "leaves and 10.9% of clostridium's."
        )
    )
    segments: list[ValueCount]


class CompositionResponse(BaseModel):
    species: str
    segment_by: str
    filter: dict[str, list[str]]
    leaves: list[LeafCompositionOut]


class UploadAccepted(BaseModel):
    """What a successful upload returns.

    Deliberately small. The work has not happened yet, so there is nothing to
    report but an id to poll and the state it starts in.
    """

    id: str = Field(
        description=(
            "The comparison's id, which is also its pair id: the two dataset "
            "ids joined by '__'. The same id addresses it everywhere."
        ),
        examples=["d9529dbc86b7__5deb6bf91e89"],
    )
    status: str = Field(
        description="Always 'pending' here; poll the status endpoint for the rest.",
        examples=["pending"],
    )
    left_id: str = Field(description="Dataset id of the left tree.")
    right_id: str = Field(description="Dataset id of the right tree.")
    poll: str = Field(
        description="The URL to poll until status leaves 'pending'.",
        examples=["/api/v1/comparisons/d9529dbc86b7__5deb6bf91e89/status"],
    )


class IsolateJoinReport(BaseModel):
    """How one uploaded isolate table met its tree. Exact matching after
    trimming, so a near miss is reported here rather than joined on a guess."""

    key_column: str = Field(description="The column whose values name leaves.")
    rows: int = 0
    rows_unmatched: int = Field(0, description="Rows whose key names no leaf.")
    rows_without_key: int = Field(0, description="Rows whose key cell is blank.")
    unmatched_examples: list[str] = Field(
        default_factory=list, description="Up to ten unmatched keys, sorted."
    )
    leaves: int = 0
    leaves_without_rows: int = Field(0, description="Leaves no row names.")
    error: str | None = Field(
        None, description="Why the table was not used. Null when it was."
    )


class PolytomyCounts(BaseModel):
    count: int = Field(description="Nodes with more than two children.")
    largest: int = Field(description="The most children any of them has.")
    added: int = Field(description="Nodes resolving them adds: k - 2 for each.")


class ComparisonStatusResponse(BaseModel):
    """Where an uploaded comparison has got to.

    One endpoint answers for the whole bundle rather than one per dataset: a
    comparison is what the user asked for, and either both trees are ingested
    and compared or the thing they asked for is not ready.
    """

    id: str
    status: str = Field(
        description="pending | running | ready | failed.",
        examples=["pending", "running", "ready", "failed"],
    )
    display_name: str
    metrics: list[str] = Field(
        default_factory=list,
        description="The metrics this comparison was uploaded to be computed with.",
    )
    metrics_ready: list[str] = Field(
        default_factory=list,
        description=(
            "Of those, the ones that produced results and can be asked for. "
            "Empty until the comparison is ready."
        ),
    )
    metrics_failed: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Metrics that were asked for and produced nothing, mapped to why. "
            "A comparison can be `ready` and still have entries here: one metric "
            "failing does not spoil the rest, so the comparison is served without "
            "it. Before this existed the only evidence was the metric's absence "
            "from `metrics_ready`, which is indistinguishable from never having "
            "asked for it."
        ),
        examples=[{"triplet": "metric 'triplet' produced no match for 'triplet'"}],
    )
    isolates: dict[str, IsolateJoinReport] = Field(
        default_factory=dict,
        description=(
            "How each uploaded isolate table met its tree, keyed `left` and "
            "`right`; a side without a table is absent. Empty until ready. A "
            "table whose key named no leaf is reported with `error` and not "
            "used, and the comparison is still ready (§15.7)."
        ),
    )
    created_at: str = Field(description="ISO 8601, UTC.")
    finished_at: str | None = Field(
        None, description="ISO 8601, UTC. Null until it succeeds or fails."
    )
    error: str | None = Field(
        None, description="Why it failed. Null unless status is 'failed'."
    )
    polytomies: dict[str, PolytomyCounts] | None = Field(
        None,
        description=(
            "Set when it failed only because a tree has polytomies, keyed `left` "
            "and `right` (a side without any is absent). POST "
            "`/comparisons/{id}/resolve-polytomies` builds it again with them "
            "resolved by zero-length branches."
        ),
    )
    ready: bool = Field(
        description=(
            "True when the comparison endpoints will answer for this id. "
            "Provided so a client polls one boolean rather than matching "
            "status strings."
        )
    )
    rerooted_from: str | None = Field(
        None, description="The comparison this one re-roots, when a re-root made it (§22)."
    )
    reroot: dict | None = Field(
        None,
        description=(
            "What the re-root was: `side`, `node` (a stored id in the original's "
            "tree), `label`, `replace`, and `before`, the original's summary per "
            "metric."
        ),
    )
    superseded_by: str | None = Field(
        None, description="A re-rooted comparison made from this one, once it is ready (§22)."
    )


class RerootRequest(BaseModel):
    """Re-root one tree of a comparison, as a new comparison."""

    side: str = Field(description="`left` or `right`: which tree to re-root.")
    node: int = Field(
        description=(
            "The stored id of the node to root above, at the midpoint of its "
            "branch. Not the root and not a child of the root."
        ),
    )
    replace: bool = Field(
        False,
        description=(
            "Delete the original once the re-rooted comparison is ready. Kept by "
            "default, marked `superseded_by`; replaced, its owner's old links "
            "answer 410 `comparison_rerooted` with where it went."
        ),
    )


class RerootAccepted(BaseModel):
    """A re-root accepted for building: poll it like an upload."""

    id: str
    status: str
    rerooted_from: str
    poll: str
    reroot: dict = Field(description="As in the status response.")


class WhoAmI(BaseModel):
    """The caller, as this server resolved them.

    Exists so a frontend can show who is signed in, and so the demo can make
    visible that it is running unauthenticated.
    """

    owner_id: str = Field(
        description=(
            "The id your data is owned by. Namespaced by issuer where there is "
            "one, so subjects from different providers cannot collide."
        ),
        examples=["local", "https://accounts.google.com:1029384756"],
    )
    subject: str = Field(description="The identity provider's own id for you.")
    issuer: str = Field("", description="Which authority vouched for this. Empty for the mock.")
    email: str = ""
    display_name: str = ""
    mock: bool = Field(
        description=(
            "True when nothing was verified. A client showing account state "
            "should say so rather than presenting a demo user as signed in."
        )
    )


class ComparisonRemoved(BaseModel):
    """What a deletion took away.

    Reports the bytes rather than returning 204, so a client can tell the user
    what happened and an operator can see a disk being reclaimed. There is no
    expiry clock, so this is the only way data leaves.
    """

    id: str
    datasets_removed: list[str] = Field(
        default_factory=list,
        description=(
            "Trees removed with it — those no comparison still refers to. A "
            "tree shared with another comparison is kept."
        ),
    )
    bytes_freed: int = Field(description="Total size of the directories removed.")
