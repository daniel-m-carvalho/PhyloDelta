# Design record

The reasoning behind **the whole project** — the rendering library (`code/lib`), the backend
(`code/server`) and the frontend (`code/web`): every decision with the alternatives that were
weighed against it, why it went the way it did, and the measurement or observation that settled it.

One file rather than three, because the decisions do not divide that way. Where the slicing budget
is chosen is a question about the browser's drawing rate and the server's summariser at the same
time; whether the export belongs to the library or the app is a question about what the library is
*for*. Splitting them by directory would file each argument under one of its halves.

It is written **as decisions are made**, one section per milestone, because the alternatives and the
evidence are the parts that stop being recoverable once the code exists. It feeds two thesis
chapters directly:

* **Proposed solution** — the *what and why*: the model of the problem and the shape of the answer.
* **Implementation** — the *how*: layouts, byte budgets, endpoints, and what was deliberately left
  undone.

Entries are formatted **Decision · Alternatives considered · Rationale · Evidence**. Where an
alternative was tried and abandoned, it is recorded as such: a design record that lists only
successes cannot answer the question an examiner actually asks, which is why the other options were
rejected.

---

## 0. The problem, and what is being claimed

The thesis claim is **client-side**. What is measured is the time and memory a *browser* spends
presenting and navigating a comparison of two large phylogenetic trees, and how that scales towards
500k+ **leaves** (~1M nodes). Stated in leaves because that is the unit of the data — a leaf is a taxon, an internal node is an inferred branch point — while noting nodes alongside, since the rendering cost is paid per node. Measured at **564,640 leaves / 1,129,279 nodes** (§34.2), at which point the browser is sent
**28.9 KB** where the comparison tool must fetch **35.5 MB** and still cannot open it (§34.16). Backend computation time and space are explicitly **not** the claim, but are reported anyway (§34.5).

That single sentence determines the architecture. If the expensive work does not have to be fast,
it should be moved off the request path entirely — computed once, offline, stored in a form that
makes serving trivial. Every decision below follows from it.

Existing tools establish the problem. **phylo.io** loads the complete tree into the browser before
it can show anything: measured on the vibrio UPGMA tree (17,646 leaves), it spends **945 ms** in
parsing alone, against **48 ms** for the same file in this project's rendering library. Its
comparison step is worse than linear — `build_table` implements Day's (1985) linear-time
construction and the matching loop that follows then discards it, giving roughly **O(n² log n)**.
Both costs are paid in the browser, on the main thread, before the first frame.

---

## 1. Foundations — parsing, canonical form, and the store

*Milestone 1. Code: `trees/newick.py`, `trees/normalise.py`, `trees/store.py`, `catalogue.py`,
`api/`.*

### 1.1 Node identity is the pre-order index

**Decision.** A node is identified by its position in a pre-order walk of the tree: a plain integer.
Every column in the store is indexed by it, and it is what appears on the wire.

**Alternatives considered.** A key derived from clade membership — a hash or sorted join of the leaf
labels beneath the node. This is what the rendering library offers as `keyByClade`, and it has the
attraction of being comparable *across* trees without a separate mapping.

**Rationale.** Clade keys are large, expensive, and — decisively — wrong for the thing being
displayed. The client never shows a full tree; it shows a pruned summary. A key derived from clade
membership changes when the clade is pruned, so it fails to match precisely in the case that
matters. Cross-tree matching is a genuinely separate concern and gets an explicit correspondence
map rather than being smuggled into the identifier.

**Evidence.** The vibrio root's `keyByClade` string alone is **93 KB**, and the library recomputes
such keys uncached, per node *and* per edge, on every refresh. An integer is O(1) to produce and 4
bytes to send.

### 1.2 Pre-order plus an interval encoding, as one structure serving two purposes

**Decision.** Alongside `parent`, each node stores `subtree_end`: the exclusive end of the
contiguous index range its descendants occupy. The subtree rooted at `i` is exactly `[i,
subtree_end[i])` in every column.

**Alternatives considered.** An explicit child-list or adjacency structure, traversed on demand; or
a separate index mapping each node to its descendant set.

**Rationale.** This is the load-bearing decision of the whole backend, because the same layout
answers two questions that would otherwise need two representations:

* **Serving a subtree is a memcpy.** No traversal, no descendant index, no per-request graph walk —
  a contiguous range of each column.
* **Robinson-Foulds is linear.** The interval *is* the cluster: the leaves under `i` are the
  leaf-valued entries of that same range. This is exactly the structure Day (1985) constructs to
  bring RF down to linear time.

The comparison index and the serving index are therefore the *same bytes on disk*, rather than two
derived representations that have to be kept in step. That is a design result worth stating in its
own right, and it is what phylo.io builds and then throws away.

**Evidence.** Asserted directly by `test_subtree_is_a_contiguous_range` and
`test_leaf_count_equals_leaves_in_range`, which check the property against an independent
parent-chain walk on every node.

### 1.3 A hand-written parser, iterative rather than recursive

**Decision.** Newick is parsed in one pass, by hand, directly into flat arrays, using an explicit
stack.

**Alternatives considered.** `ete3` and `Bio.Phylo`. Recursive descent, which is the natural way to
write a grammar this small.

**Rationale.** Both libraries build a Python object per node, which is precisely the per-node cost
being designed out; `ete3` is additionally near-unmaintained. The parser is ~200 lines and removes a
heavy dependency from the ingest path.

Recursion is not merely inelegant here, it is **unsafe**: a recursive descent parser recurses once
per level of nesting, and these trees are pathologically unbalanced.

**Evidence.** Measured depths: vibrio UPGMA is **443** levels deep and clostridium UPGMA **604**,
where balanced trees of those sizes would be ~15 and ~15. `test_deep_tree_does_not_recurse` parses a
20,000-level caterpillar, which would exhaust the interpreter stack under recursion.

Parse times into columns, whole file: **81 ms** (vibrio UPGMA), **112 ms** (vibrio NJ), **132 ms**
(clostridium UPGMA) — for context, phylo.io takes 945 ms on the first of those.

### 1.4 Unary nodes are suppressed at ingest

**Decision.** Internal nodes with exactly one child are removed during ingestion, their branch
length added to their child's. The count is recorded in the tree's header as `suppressed_unary`.

**Alternatives considered.** Store the file's topology verbatim and tolerate unary nodes everywhere
downstream. Reject such files.

**Rationale.** *This was found in the data, not anticipated.* The store's contract to the rest of
the backend is a rooted binary tree — `n_nodes == 2 * n_leaves - 1` — and `vibrio-nj-tree.nwk` is
written as `(X);`, a root with a single child. A unary node is not cosmetic:

* It **duplicates a bipartition**. A node's cluster is the leaf set beneath it, and a unary node's
  cluster is identical to its only child's. RF is defined over the *set* of bipartitions, so a
  duplicate either inflates a naive count or silently collapses depending on the implementation —
  exactly the class of off-by-one that makes two RF implementations disagree by one and sends you
  looking in the wrong place.
* It **wastes a slice entry** and draws the user a branch point that is not one.

Suppression is the standard fix and preserves every root-to-leaf distance. Tolerating unary nodes
would mean defending against them in the metric, the summariser and the renderer instead of once at
the door. Rejecting the file would discard a real dataset over a formatting convention.

The consequence must be stated rather than assumed: the stored pre-order indices are **this store's
canonical form, not offsets into the source file**. Since node identity is defined as the pre-order
index *in this store* (§1.1), that is coherent — but it is why the header records it.

**Evidence.** Child-count census over all three trees: vibrio UPGMA `{2: 17,645}`, clostridium UPGMA
`{2: 27,961}`, vibrio NJ `{1: 1, 2: 17,644}` — one unary node, at pre-order index 0, the root. After
suppression all three satisfy `n = 2L − 1`, asserted at ingest by `assert_rooted_binary` and in
`test_real_trees_are_binary_and_rooted`.

### 1.5 Raw memory-mapped columns, not Parquet, HDF5 or a database

**Decision.** One directory per tree, one flat binary file per column (`parent.uint32`,
`subtree_end.uint32`, `depth.uint16`, `leaf_count.uint32`, `branch_len.float32`), plus a
length-prefixed label blob and a JSON header. Read with `np.memmap`.

**Alternatives considered.** Parquet; HDF5; SQLite or a relational store; JSON.

**Rationale.** The access pattern is fixed by §1.2: a *contiguous index range per column*. That is
the one thing a flat memory-mapped array does perfectly, with no dependency. Parquet's row groups
and compression both work against random range access. HDF5 adds a large native dependency for the
same result. A relational store would build an index over rows that are already addressed by
position. Memory mapping also means nothing is deserialised at startup and nothing is retained in
the process heap between requests — the kernel's page cache does the caching, shared across workers,
and a 200-node slice of a 56k-node tree pages in roughly 200 nodes' worth of each column.

The format is deliberately boring: a reader in any other language is an `mmap` and a dtype. That
matters for the requirement that metrics may be written in any language.

**Evidence.** Measured on the real trees: **24.7–24.8 bytes per node** (871 KB each for the two
vibrio trees, 1.32 MB for clostridium; the whole vibrio pair is 1.66 MB). Storage is not the
constraint — computation is. Asserted by
`test_storage_cost_per_node`.

### 1.6 Payloads are positional, never keyed

**Decision.** Parallel arrays in one agreed order. Topology and comparison values for the same slice
align index for index. No `{node_key: value}` objects anywhere on the wire.

**Alternatives considered.** Keyed JSON objects, which are self-describing and robust to
reordering.

**Rationale.** Alignment removes the key entirely, and runs of similar floats compress far better
than high-entropy hash strings. The robustness argument is weak here because the ordering is not
incidental — it is the pre-order index, which is the identity.

**Evidence.** Measured with real gzip on 17,645 values: **41 KB positional against 236 KB keyed**, a
**5.7×** reduction end to end.

### 1.7 Any two trees sharing labels may be compared; the server reports, it does not forbid

**Decision.** `/api/datasets` offers a pair whenever the two trees share at least one leaf label,
measured, regardless of species. Each pair carries the evidence for its own comparability:
`same_species`, `label_match`, `shared_leaves`, `shared_fraction`, and a `caution` string when the
matching is suspect. Only pairs with *no* shared label are omitted, because no clade-based metric is
defined without some correspondence between the leaves.

**Alternatives considered, and initially chosen.** Restrict pairs to a single species. The reasoning
was that sequence types are numbered per species, so a vibrio ST 11 and a clostridium ST 11 are
unrelated organisms, and matching them by label would produce a confident, plausible, meaningless
number.

**Why that was wrong.** The observation is right; the conclusion was not. Looking for similarity
across datasets is ordinary phylogenetic practice, and whether a given comparison is worth making is
a judgement for the person making it, not a policy for the server to enforce. Comparable tools
compare whatever two trees they are given. A tool that refuses is not safer, only less useful — and
the refusal would have been silent from the user's point of view, since the pair simply would not
have appeared.

What the original concern genuinely justifies is **disclosure, not prevention**: the server states
what it matched and on what basis, and the client can surface that.

**Evidence — the reason disclosure is enough.** Measured on the real trees:

| | shared labels | RF | shared clades | normalised RF |
|---|---|---|---|---|
| vibrio NJ vs vibrio UPGMA | 17,645 (100%) | 6,825 | 10,819 | 0.193 |
| clostridium vs vibrio | 17,490 (**99.1%**) | 17,487 | **2** | **0.500** |

The cross-species pair overlaps on 99.1% of labels and yields **two** shared clades out of 17,489 —
a normalised RF of 0.500, the maximum. The data makes the point more convincingly than a refusal
would have: coincidental label collision produces no shared structure, and that is visible in the
result. The caution explains *why* before the user has to work it out.

**Consequence for the frontend.** Both presentation modes the requirement asks for work on any pair:
branch colouring from the `similarity` gradient, and leaf colouring from `corresponds` — a leaf with
`NO_CORRESPONDENCE` exists in only this tree. Measured: 1 such leaf in the vibrio pair, 156 in the
cross-species pair.

**Still open:** a pair could also be made comparable by an explicit crosswalk between two label
spaces — the same isolates typed under different schemes, or at different HierCC levels, which the
isolate TSVs could supply through `Uberstrain`/`Barcode`. `label_match` exists to name that case
("identity" today) so the field does not have to be added later.

### 1.8 goeBURST files are out of scope

**Decision.** The catalogue matches `*-{upgma,nj}-tree.nwk` only. The three goeBURST files in
`datasets/gen_trees/` — including `salmonella-100k` — are not ingested.

**Rationale.** goeBURST produces minimum-spanning **forests**: multi-root, with data on internal
nodes. Neither the RF bipartition model nor the rooted-subtree slicing model applies. This is a
scope decision taken with the supervisor, recorded here so its absence is not read as an oversight.

### 1.9 Python 3.12, pinned

**Decision.** `requires-python = ">=3.12,<3.13"`, with the interpreter provisioned by `uv`.

**Rationale.** The machine's default is Python 3.14.6. Pinning removes wheel-availability risk from
the dependency set and makes the environment reproducible on the school server from
`pyproject.toml` + `uv.lock` alone.

### 1.10 Relationship to the reference algorithm (Branco, Vaz & Francisco, 2024)

The preparation of trees for the metric follows **Branco, A.P.; Vaz, C.; Francisco, A.P.,
"Computing RF Tree Distance over Succinct Representations", *Algorithms* 2024, 17, 15**
(doi:10.3390/a17010015), reference implementation at `pedroparedesbranco/TreeDiff`.

**Where this store is identical to the paper.** On every point that bears on correctness:

| Paper | Here |
|---|---|
| "each node is mapped to a unique index given by the tree pre-order traversal" (§3.1) | pre-order index is node identity (§1.1) |
| cluster `c(v) = L(T(v))`; all descendants lie between a node's opening and closing parenthesis (§3.1) | `[i, subtree_end[i])`, which is that span, decoded (§1.2) |
| `NumLeaves(bv, p)` (Table 1) | the `leaf_count` column |
| per-node weight vector for wRF (Def. 3, Alg. 1) | the `branch_len` column |
| `CodeMap`: an n-integer array, tree-1 index to tree-2 index, built from a temporary label hash table during parsing (§4.1, Alg. 1 ll. 26-29) | the correspondence map, milestone 2 — this design is adopted rather than reinvented |

**Decision.** Store the tree as **explicit fixed-width columns** rather than as the paper's succinct
balanced-parentheses bit vector.

**Alternatives considered.** The paper's representation: `2n + o(n)` bits per tree, with
`FindClose`, `Enclose`, `LCA`, `NumLeaves` and `ClusterSize` computed on demand in `O(log n)` via
SDSL (`bp_support_sada`).

**Rationale.** This is not a different model of the tree; it is the *materialised* form of the same
one. `subtree_end[i]` is precisely `PreOrderMap(FindClose(p))` and `leaf_count[i]` is `NumLeaves` —
the same quantities, computed once at ingest instead of per call. The cost is ~200 bits per node
against ~2; the gain is `O(1)` instead of `O(log n)` on every lookup.

The paper identifies this exact axis as its own trade-off: *"expected trade-offs on running time
overhead versus space requirements due to the use of succinct data structures."* It optimises for
space, because its object is computing distances over very large trees within a memory budget. This
store has a **second obligation the paper's does not**: serving arbitrary subtree slices to a browser
on request. A contiguous memory-mapped range serves that as a memcpy, whereas a bit vector requires
`O(log n)` primitive operations per node *on the request path* — the one place in this system where
they cannot be afforded, because the request path is what the thesis measures.

The paper's motivating constraint also does not bind at present scale: the whole vibrio pair is
1.66 MB stored (§1.5). It would bind at 500k+ nodes, which is why the succinct representation is
**deferred rather than rejected**. Because the columns are exactly the outputs of the paper's
operations, substituting sdsl-lite later is contained behind `TreeReader` and changes no caller.
(sdsl-lite is C++-only, so that step is also the natural occasion for the native core.)

**Evidence — and a correction this reading produced.** The paper's Algorithm 2 (l. 29) computes

    distance = (numInternalNodes1 + numInternalNodes2 - 2 x equalClusters) / 2

using the **internal-node count as a proxy for the number of non-singleton clusters**. That
substitution is valid only if no two nodes of a tree share a cluster — which is exactly what a unary
node violates, its cluster being identical to its only child's. Had `vibrio-nj` been stored verbatim
(§1.4), this algorithm would have read 17,645 clusters where there are 17,644 distinct ones, and the
RF distance would have been wrong by one with nothing in the output to indicate why. The
canonicalisation in §1.4 is therefore a **precondition of the reference algorithm**, not a tidying
step.

**Two conformance details recorded for milestone 2**, both from §3.3 and Algorithm 2, and both
places where implementations silently differ from one another:

* **Singleton clusters are not counted** — "since they occur in both trees".
* **The result is divided by two**, consistent with the paper's note that "most software
  implementations usually divide the RF distance by 2".

A third point constrains milestone 2 directly: the method assumes a **bijection** between the two
label sets (§3.3 builds a permutation between them). The vibrio pair does not have one — see
*Findings carried forward* — so the reconciliation has to be explicit and reported.


## 2. Validating the reference implementation

*Feasibility gate before adopting the paper's succinct representation. Code:
`native/build_treediff.sh`.*

### 2.1 Decision: adopt the succinct representation, with the columnar store as its reference

**Decision.** Move to the paper's balanced-parentheses representation for the stored topology.
Retain the columnar implementation as the reference against which the succinct one is validated.

**Alternatives considered.** Keep the columnar store indefinitely. Adopt the succinct store
immediately and drop the columnar one.

**Rationale.** Three arguments, of which only the first was obvious at the outset:

1. **Space.** Like-for-like — both serving leaf labels and branch weights — the succinct store is
   ~6.3 B/node against ~24.7 B/node, about **4x**. (The headline 11x against the paper's 2.2 B/node
   is not a fair comparison: the paper's tool stores a *permutation between two trees* and never
   serves a label to anyone, because it prints a number and exits.) This matters for an eventual
   PHYLOViZ merge: at 100 trees of 1M nodes it is 2.36 GB against 210 MB.
2. **The native core is already a hard requirement**, not additional scope. A faster language
   called from Python was a stated constraint from the start. Pointing that work at a
   representation the supervisors published, with a reference implementation that already exists,
   satisfies the constraint and the space concern with one piece of work instead of two.
3. **An earlier argument of mine against it did not survive checking** and is withdrawn: I claimed
   `O(log n)` primitives could not be afforded on the request path. A slice is budget-bounded at
   ~500 nodes; at `log2(1M) ~ 20` that is ~10,000 primitive operations for an entire slice, tens of
   microseconds against a 50 ms budget. The `O(1)` columns buy nothing a user could perceive and do
   not justify 4x the space.

**Sequencing.** Correctness first, representation second. The columnar implementation is easy to
inspect and becomes the oracle for the succinct one; swapping both the representation and the metric
at once would leave a wrong answer with two candidate causes. The by-product is a thesis result
rather than duplicated effort: two representations of the same trees, computing the same distances
on real data, measured — which replicates the paper's own reported trade-off on a dataset it did not
use.

### 2.2 The reference implementation does not build unmodified, and five fixes are needed

**Evidence.** `TreeDiff` and `sdsl-lite` on macOS 27 / arm64, CMake 4.4.3, Apple clang 21:

| # | Failure | Cause | Fix |
|---|---|---|---|
| 1 | CMake refuses to configure sdsl | `cmake_minimum_required(VERSION 2.8.7)`; CMake 4.x removed < 3.5 compatibility | `CMAKE_POLICY_VERSION_MINIMUM=3.5` |
| 2 | `fatal error: 'process.h' file not found` | sdsl tests for `"Clang"`, but Apple's compiler id is `"AppleClang"` and the default path `/usr/bin/c++` does not match `.*clang.*` either, so it falls through to the **MSVC** branch and includes a Windows header | `CXX=/usr/bin/clang++` |
| 3 | `no member named 'm_select1'` | An upstream typo in `louds_tree.hpp`: `tree.m_select1` should be `tree.m_bv_select1`. Unnoticed since 2015 because `swap` was never instantiated | patch the two lines |
| 4 | link failure | `-static` in TreeDiff's Makefile; macOS ships no static libc | clang flags from TreeDiff's own README |
| 5 | wRF wrong at scale | see §2.3 | rebuild with `double` |

All five are captured in `native/build_treediff.sh`, which ends by reproducing the paper's
documented example (RF = 1, exclusive clusters 3 and 7) exactly. **This is a maintenance cost that
an eventual PHYLOViZ merge inherits**, and it belongs in the space/complexity trade-off rather than
being discovered later.

### 2.3 wRF loses precision in float32 on real branch lengths

**Evidence.** Comparing a tree with **itself**, where the answer must be 0:

| Tree | `float` (as shipped) | `double` |
|---|---|---|
| vibrio-upgma | **-28.4947** | 1.95e-08 |
| clostridium-upgma | **-11.5768** | -2.75e-09 |

The weighted variants accumulate in `float`, and compute wRF by summing every weight in both trees
and then correcting downward per shared cluster (paper §3.4). On vibrio UPGMA the running total is
**4.78e6** while each correction is of order 1, so the cancellation falls below float32 resolution
(spacing 0.5 at that magnitude). Small trees are unaffected, which is why it does not show up in the
paper's examples: this is a property of **UPGMA branch lengths**, which are cumulative distances
summing into the millions, not of the algorithm.

A negative distance is the useful signal here — it is impossible by definition, so the defect
announces itself provided anyone compares a tree with itself. That check is now a test.

*Correction to my own process:* the first attempt to test this appeared to disprove it, because the
`sed` used `\b`, which BSD sed does not support, so the "double" binary was a byte-identical copy of
the float one. The hypothesis was right; the experiment was broken. Recorded because an experiment
that silently does nothing is the failure mode most likely to recur.

### 2.4 Canonicalisation is a precondition of the reference implementation, and it crashes without it

**Evidence.** `vibrio-nj-tree.nwk` compared with **itself**:

* as shipped (unary root): `Assertion failed: (i > 0 and i <= m_arg_cnt), select_support_mcl.hpp:349`
* after §1.4 canonicalisation: `-4.80e-09`, i.e. zero

This is a stronger result than §1.4 anticipated. The unary root was justified there on the grounds
that it duplicates a bipartition and would miscount. In the reference implementation it does not
miscount — it **aborts**. The canonicalisation is load-bearing, not tidying.

### 2.5 The `rf_day` baseline is unreliable at scale

**Evidence.** Comparing trees with themselves, where the answer must be 0:

| Input | `rf_day` |
|---|---|
| `tree_examples/treeA` vs itself (7 nodes) | 0 |
| vibrio-nj as shipped vs itself | **207** |
| vibrio-nj canonicalised vs itself | **350** |
| vibrio-upgma vs itself | **11,831** |

`rf_day` is the paper's *baseline for comparison*, not its contribution — the contributions,
`rf_postorder` and `rf_nextsibling`, are correct on all these inputs. But it means `rf_day` cannot
be used as an oracle, and any timing comparison against it is comparing against something that does
not compute the right answer.

**The error grows with the tree, and the between-tree distances are wrong too.** Re-measured across
the benchmark ladder, the self-comparison — still an answer that must be 0 — returns 689 at 1,000
leaves, 1,732 at 2,500, 3,515 at 5,000, 7,066 at 10,000 and 12,493 on the reconciled vibrio pair.
Monotone in the leaf count, which is what makes it dangerous: it is not an occasional stumble on
one input but a result that always looks the right *size*. Its distance between the two real trees
is 13,686, and that number sits between the two defensible answers — this store's 6,825 and the
13,650 DendroPy and ETE3 report (§34.19) — so it cannot be rescued by reinterpreting the convention
either.

**Its source was not read.** `rf_day` is 41 KB against the other binaries' 253 KB and appears not to
link sdsl, so a different input convention is as plausible an explanation as a defect. What is
established is the failing control, which is enough to exclude it as an oracle and not enough to
call it broken. Noted alongside the `phylodiff` defect in *Corrections*: three of the
five RF implementations examined for this project are wrong on real input.

### 2.6 The conformance target for milestone 2

**Evidence.** vibrio UPGMA vs NJ, restricted to the 17,645 shared leaves (ST 211 is absent from the
NJ tree, §*Findings carried forward*), unary nodes suppressed in both:

* **RF = 6,825**, agreed by `rf_postorder` and `rf_nextsibling` independently — **TreeDiff's
  halved convention**. This store reported the same number until the `rf` metric's v2 and now
  reports the full symmetric difference, 13,650 (§34.19); the gate is unchanged, as a statement
  about TreeDiff
* both self-comparison controls return **0**
* computed in **32 ms**
* wRF on the same pair = **1.2304e6**
* `info` reports **6,825 exclusive clusters in each tree**, as **pre-order indexes** in `[0, 35289)`

That last point matters beyond conformance: the reference implementation already emits per-clade
differences keyed by pre-order index — the identity convention adopted in §1.1, arrived at
independently. The membership half of the per-clade output required by this project is therefore
directly available from it, and only the Jaccard gradient has to be added.

**TreeDiff's pre-order indexes are 1-based; this store's are 0-based.** Verified against the
paper's own documented example: it reports treeA cluster `{A,B}` as index 3 where this store has it
at 2, and treeB `{A,C}` as 7 where this store has 6. Every index crossing that boundary needs the
offset. It is recorded because it is exactly the kind of off-by-one that produces a plausible but
wrong picture rather than an error — it first appeared here as a clade-size histogram in which a
third of the "differing clades" were leaves, which is impossible, since RF judges only internal
nodes. The assertion `all exclusive indexes are internal nodes` is kept as the guard.

### 2.7 RF is binary per clade, which is why Jaccard is a requirement and not a refinement

**Evidence.** RF's verdict on a clade is *present* or *absent* — there is no degree. On the vibrio
pair (17,645 shared leaves, 17,644 judgeable clades per tree):

| | |
|---|---|
| clades RF calls identical | 10,819 (61.3%) |
| clades RF calls different | 6,825 (38.7%) |

and the clades it calls different span the entire size range:

| clade size (leaves) | count |
|---|---|
| 2 | 733 |
| 3–4 | 886 |
| 5–10 | 1,255 |
| 11–100 | 2,456 |
| 101–1,000 | 1,096 |
| 1,001–8,600 | 399 |

A clade of **8,600 leaves** receives the same verdict as a clade of **2**: "not present in the other
tree". RF cannot express that the first may be 99% preserved while the second shares nothing. The
mechanism is visible on a 10-leaf example: swapping a single leaf between two clades marks **four**
clades different, because one misplaced leaf invalidates every ancestor on its path to the root,
regardless of how much of each ancestor's membership survives.

**Consequence for the design.** The two required per-clade outputs are not two views of one
computation; they answer different questions and neither substitutes for the other:

* **membership** (from RF) — *is this clade exactly preserved?* Binary, exact, standard, citable,
  and already emitted by the reference implementation.
* **Jaccard gradient** (to be built) — *how much of this clade survives, and where did it go?* For
  each clade, its best corresponding node in the other tree and the continuous overlap
  `|A ∩ B| / |A ∪ B|`.

The gradient is what a colour scale can render, and it is the only one of the two that distinguishes
a near-miss from a total rearrangement. It is not part of the paper, so it is ours to implement and
validate; RF remains the citable headline distance and the exact-match layer beneath it.

*Also available, not yet used:* TreeDiff ships a **Triplets** metric (`trip_treediff`, `trip_sht`),
which is inherently more granular than RF because it scores agreement over leaf triples rather than
whole clades. Both binaries build and are a candidate second entry in the metric registry.


### 2.8 What is presented: a graded dissimilarity, not RF's difference set

**Decision.** The per-clade visual encoding is a **continuous** dissimilarity,
`1 - Jaccard(clade, best corresponding node)`. RF supplies the headline distance and an exact-match
overlay, but is not the colour scale.

**Alternatives considered.** Colour clades directly by RF membership — the literal inverse of a
consensus tree, showing what the two trees do *not* agree on. This is the obvious reading of the
requirement and it is what RF's `info` output hands you ready-made.

**Rationale.** It fails empirically, for the reason established in §2.7. Measured on the vibrio
pair, the proportion of clades RF calls "different", by clade size:

| clade size (leaves) | total | different | % |
|---|---|---|---|
| 2 | 4,691 | 733 | 15.6% |
| 3-4 | 3,769 | 886 | 23.5% |
| 5-10 | 3,682 | 1,255 | 34.1% |
| 11-100 | 3,897 | 2,456 | 63.0% |
| 101-1,000 | 1,199 | 1,096 | **91.4%** |
| 1,001-8,600 | 406 | 399 | **98.3%** |

RF's difference set **saturates precisely where discrimination is needed**. Nearly every large clade
is "different", because a single misplaced leaf invalidates every ancestor on its path and large
clades accumulate the disagreements of everything beneath them. A user opening the comparison
zoomed out sees the whole upper tree flagged, which is indistinguishable from no information. The
binary encoding is at its least informative exactly at the scale the thesis is about.

A graded measure still separates a clade that is 99% intact from one that shares nothing, in the
range where RF has gone flat.

**The delivered per-clade payload**, positional and aligned to the slice (§1.6):

| field | type | use |
|---|---|---|
| `jaccard` | f32 | the colour gradient - how much of this clade survives |
| `corresponds` | u32 | pre-order index of the counterpart in the other tree - click-to-jump and side-by-side linking |
| `exact` | bit | RF's verdict - an overlay/filter, "show only exactly preserved clades" |

plus RF itself (6,825, and normalised) as the citable summary statistic. This mirrors phylo.io's
best-corresponding-node plus Jaccard colouring, so the presentation model is established practice
rather than invention; what differs is that it is computed once offline and delivered sliced (§1.1).

**A consequence worth stating, with its limit.** The RF traversal already computes, for each clade
`A` of tree 1, the LCA in tree 2 of `A`'s taxa and that node's leaf count (paper §3.3, Alg. 2).
Because the LCA's cluster `B` contains all of `A`'s leaves, `A` is a subset of `B`, so
`Jaccard(A,B) = |A| / |B|` - the same two numbers RF compares for equality, divided instead of
compared. A gradient is therefore almost free from the same pass.

**But the LCA is not in general the best corresponding node.** If `A = {1,2}` and the LCA in tree 2
is a 100-leaf clade, `|A|/|B| = 0.02`, while a descendant `{1,2,3}` scores 0.67. So `|A|/|B|` is a
**lower bound** on best-match similarity, and using it unqualified would systematically overstate
how much has changed - the very error this section exists to avoid. True BCN requires a search below
the LCA.

**Settled in milestone 2 by measurement — see §3.3.** Both were implemented and compared on the
vibrio pair. The gap is material (653 clades where the cheap estimate says < 0.1 and the true best
match says > 0.5), so the search is shipped and the LCA ratio is retained only for comparison.

## 3. The metric: Robinson-Foulds and the similarity gradient

*Milestone 2. Code: `metrics/`, `trees/reconcile.py`, `precompute/pipeline.py`.*

**Gate met.** RF on the vibrio pair = **6,825**, shared clades = **10,819**, matching the reference
implementation exactly (§2.6). Self-comparison of a real tree returns 0. 59 tests pass.

### 3.1 Reconciliation is explicit, reported, and refuses rather than guesses

**Decision.** Before any comparison, both trees are restricted to their shared leaf labels, the
result is re-canonicalised, and the dropped labels are recorded in the stored comparison's notes.
A pair with no shared labels is refused.

**Rationale.** RF is defined only over a common leaf set, and the vibrio pair does not have one -
`vibrio-nj` lacks ST 211. Handed the files unreconciled, the reference implementation neither warns
nor skips: it indexes past the end of its label mapping and aborts (§2.4). Silent partial
reconciliation would be worse still, so the choice is between failing loudly and reporting
explicitly; this reports.

Pruning a leaf leaves its parent unary, so §1.4's canonicalisation runs again afterwards - the
invariant is re-established, not assumed.

**Evidence.** `dropped_from_right: ["211"]`, 17,645 shared leaves, in the stored pair's metadata.

### 3.2 Two independent mechanisms, cross-checked on every run

**Decision.** The shared-clade count is computed twice by different means, and the metric raises if
they disagree.

* **LCA test** - a left clade is present in the right tree iff the smallest right clade containing
  all its taxa has exactly as many leaves. This is the reference implementation's formulation
  (paper §3.3), and it also yields the corresponding node.
* **Day's interval test** - a left clade is present iff its taxa occupy a *contiguous* run of the
  right tree's leaf order and that exact run is one of the right tree's clades. No LCA at all.

**Rationale.** Three of the five RF implementations examined for this project return wrong answers
on real input (§2.5, and `phylodiff` in *Corrections*). All three were wrong *silently* - they
produce a plausible number. An assertion between two mechanisms that share no machinery is cheap
insurance against joining them. Left/right symmetry of the shared count is asserted for the same
reason.

**Evidence.** Both agree at 10,819 on the vibrio pair; neither assertion has fired.

### 3.3 The similarity gradient uses a true best-match search, not the free LCA ratio

**Decision.** Per-clade similarity is Jaccard overlap against the **best** corresponding clade in
the other tree, found by search. The free LCA ratio `|A|/|B|` is retained behind a flag for
comparison, not shipped.

**Alternatives considered.** The LCA ratio, which §2.8 established comes free from the same pass the
RF test needs, and which is a *lower bound* on best-match similarity.

**Rationale.** §2.8 left this open deliberately, to be settled by measurement rather than by
assumption. Measured on the vibrio pair, over 17,644 clades:

| | LCA ratio | best match |
|---|---|---|
| mean similarity | 0.7860 | 0.8618 |
| median | 1.0000 | 1.0000 |

| gap between them | clades | share |
|---|---|---|
| any difference | 4,171 | 23.6% |
| more than 0.10 | 3,330 | 18.9% |
| more than 0.25 | 2,228 | 12.6% |
| **LCA says < 0.1 where best match says > 0.5** | **653** | 3.7% |

The last row is the decisive one: on 653 clades the cheap estimate would render a *more than half
preserved* clade as almost entirely lost. That is the same class of error §2.8 exists to avoid -
misrepresenting how much changed - so the cheap version fails on its own terms.

The cost of being right is **12.6 s** for the whole pair, against 0.15 s. Both are negligible for
work done once, offline, and neither is on the request path. RF itself and the exact-match verdict
are identical under both, exactly as the theory predicts, which is itself a useful check.

**Provenance.** The measure itself — best corresponding node by maximum Jaccard overlap — is
**TreeJuxtaposer's** (Munzner et al. 2003, §3), reached here through Phylo.io (`worker_bcn.js`),
which cites it for the score; not original here, see *References and provenance*. What differs is
that Phylo.io approximates the candidate set with MinHash/LSH in the browser, while this is exact
and computed offline.

**Implementation.** For a clade `A` and a candidate `C`, `|A n C|` is the count of A's taxa falling
in C's contiguous leaf range - two binary searches. Evaluating every candidate at once with numpy
makes it `O(n log a)` per clade instead of the `O(n * a)` a naive set intersection would cost.

### 3.4 Values are projected back onto the stored trees before they are stored

**Decision.** A comparison is computed against reconciled trees, then projected back onto the
*stored* trees' pre-order indexing before being written. Nodes with no counterpart are written as
NaN similarity and `NO_CORRESPONDENCE`, never left at a default.

**Rationale.** The API serves stored trees under stored node ids. Dropping one leaf from a
17,646-leaf tree shifts every index after it, so values computed on the reconciled tree are offset
against the tree they describe. The failure mode is the dangerous one: every array is individually
well-formed and the picture merely attaches the wrong values to the wrong clades. `corresponds`
needs translating too, since it points into the *other* tree's reconciled indexing.

Marking absent values explicitly matters for the same reason - a leaf present in only one tree is a
real thing to show the user, greyed, rather than something to hide or to fake a value for.

**Evidence.** On the stored vibrio pair: exactly **two** right-tree nodes carry no value - ST 211 and
the internal node it leaves unary - and **zero** of 17,645 leaves point at a counterpart carrying a
different label. That last assertion is a permanent test; it fails under any index shift.

### 3.5 The metric contract is data, not a Python type

**Decision.** A metric is a directory with a `metric.json` manifest plus an implementation. Two
invocation kinds are defined: `python` (imported in-process) and `subprocess` (trees in, results
out, as JSON on stdio). Every metric returns the same shape, so neither the API nor the frontend
knows which produced a result.

**Rationale.** "Metrics addable in any language" was a stated requirement. Defining the contract in
terms of a manifest and a data shape rather than a Python base class is what makes that true rather
than aspirational: a C++ binary or an R script satisfies it with no Python at all. The columnar
store supports the same goal - a reader in another language is an mmap and a dtype (§1.5).

The `subprocess` kind is defined and documented but deliberately not yet wired up; `load()` raises a
message saying so. Declaring a contract costs little, and pretending to implement one costs a lot.

**Capabilities are declared, not probed.** The manifest states `per_clade`, `symmetric`, `weighted`,
`requires_shared_leaf_set`, and `/api/metrics` passes them through, so the frontend can enable or
grey out controls without trial calls.

### 3.6 Comparison storage

9 bytes per node per side - 4 similarity (f32) + 4 corresponds (u32) + 1 exact (u8) - in the same
flat-column, memory-mapped form as the tree store, indexed by the same pre-order position. A slice
of a comparison is therefore the *same contiguous range* as the slice of topology it accompanies,
which is what lets the two be read and shipped together, aligned index for index (§1.6).

**Measured:** the whole vibrio pair, both sides, is **621 KB**.

## 4. Slicing: what the client actually receives

*Milestone 3. Code: `trees/summarise.py`, `api/routes_trees.py`.*

**Gate met.** A 500-tip slice of the 17,646-leaf vibrio tree is served in **6.6 ms** (target: under
50 ms). 95 tests pass.

### 4.1 Summarisation runs on the server, not the client

**Decision.** `GET /api/trees/{id}/slice?root=&budget=` returns a subtree already reduced to a leaf
budget. The client asks for what it can afford to draw and receives only that.

**Rationale.** The rendering library already reduces a tree to a budget in the browser
(`prepareTree`), so the rule is not new — what is new is applying it *one step earlier*. Nodes the
client would have discarded after downloading and parsing them are never sent. That is the whole
client-side argument in one sentence: not "draw fewer nodes" but "never receive them".

**Evidence.** Payload and latency against the source file phylo.io loads in full:

| budget | tips | nodes | JSON | gzipped | latency |
|---|---|---|---|---|---|
| 10 | 10 | 19 | 1 KB | <1 KB | 1.4 ms |
| 50 | 50 | 99 | 4 KB | 2 KB | 1.7 ms |
| 200 | 200 | 399 | 15 KB | 5 KB | 3.5 ms |
| 500 | 500 | 999 | 36 KB | 12 KB | 6.6 ms |
| 2,000 | 2,000 | 3,999 | 142 KB | 42 KB | 21.6 ms |
| **whole tree** | 17,646 | 35,291 | **534 KB** | 193 KB | — |

A 500-tip slice is **15x smaller** than the source file and still represents all 17,646 leaves — 500
individually, the rest behind wedges. Latency scales with the budget, not with the tree: the cost of
a slice is the size of the answer, because the interval encoding makes finding it free (§1.2).

### 4.2 Conservation: a slice defers detail, it never discards it

**Decision.** Every leaf of the requested subtree is either displayed or counted inside exactly one
wedge. A tip standing for an unexpanded clade carries `true_leaf_count`, the clade's size in the
**full** tree.

**Rationale.** This is the property that makes navigation possible at all. If a slice could drop
clades silently, the user would have no way to know something was there, and no id to ask for it
with. Because it cannot, expanding a wedge is just another slice rooted at that wedge's id — the
navigation loop closes with no extra machinery.

It also gives the strongest available test. `displayed_leaves - wedges + hidden_leaves ==
total_leaves` is checked at every budget on both real trees and on constructed ones; any
apportionment bug breaks it immediately.

**Evidence.** Holds at budgets 1, 2, 7, 25, 100, 500 on vibrio (17,646) and clostridium (27,962),
and on a 5,000-level caterpillar.

### 4.3 Two deliberate divergences from the library's `prepareTree`

The *selection priority* is the library's, unchanged: visit the largest subtree first, so a tight
budget spends its detail on the most prominent clades. Two things had to change because a slice
crosses a wire.

**An unexpanded clade is emitted as a wedge, not descended into.** The library, given a budget of
one for a clade, descends and returns a single arbitrary leaf. It can afford to: its pruned clone
keeps an `origin` pointer back to the real subtree, so the wedge is still drawn at the true size
(`clade_shape.ts:161`). Across a wire there is no pointer. A tip that is really 8,441 leaves has to
say so, or the client cannot size the wedge or know there is anything to navigate into.
`true_leaf_count` is that pointer's wire encoding — and this is the `trueLeafCount` change the plan
anticipated, arriving where it was actually needed.

**Budget is reserved so that no sibling vanishes.** Taken literally, the library's apportionment
lets the largest child consume everything. *Measured*: at a budget of 500 on the vibrio tree it
descends into one corner, returns 500 real leaves — and the other **17,146 disappear without
trace**, with 0 wedges emitted. That is a sound safety net in the browser, where `prepareTree` is
handed a tree that user collapse state has already reduced and the budget rarely binds. It is the
wrong rule for the first thing a user sees. Holding back one unit per remaining sibling makes every
clade appear, expanded if it fits and as a wedge if it does not.

This was caught by the conservation check above, not by reading the code — the first implementation
was a faithful port and reported `accounted 500/17,646`.

### 4.4 Slices carry stored ids, and parents are local

**Decision.** `nodes.id` is the pre-order index in the **stored** tree. `nodes.parent` is an index
into the returned arrays (-1 at the slice root), not a stored id.

**Rationale.** The two do different jobs. `id` is the join key — it addresses comparison values
(§3.4), metadata, and the next slice request, and it is the same number across all of them. `parent`
exists only to rebuild the nesting the client draws, so a local index is smaller and needs no lookup
table. Conflating them would force the client to build a map before it could draw anything.

`parent[k] < k` holds by construction, since the flatten is pre-order — asserted in tests, and it
lets a client build the tree in one forward pass.

### 4.5 Iterative, not recursive

The library recurses, which is safe in a browser because it recurses over an already-pruned tree.
The server summarises the **real** tree, which is 604 levels deep, and a budget-driven descent down
a caterpillar spine is bounded by the budget rather than by depth. The summariser is therefore a
stack machine. Tested against a 5,000-level caterpillar, which the recursive form cannot survive.

### 4.6 A budget ceiling, as a guard rail

`budget` is capped at 50,000 tips and rejected below 1 (HTTP 422). The cap is not a recommendation —
a client drawing that many tips is already past the point slicing exists to avoid — but it stops a
single request from materialising an entire 500k-leaf tree in memory.

## 5. Serving comparisons

*Milestone 4. Code: `api/routes_comparisons.py`, `metrics/registry_pairs.py`.*

**Gate met.** Comparison values arrive in the same order as the topology they describe, index for
index, verified at budgets 5, 50 and 300. 110 tests pass.

### 5.1 Values are gathered, never recomputed

Comparison values are stored indexed by stored-tree pre-order position (§3.4, §3.6) — the same index
a slice reports in `nodes.id`. Serving values for a slice is therefore a gather at those positions:
no search, no join, no recomputation, and no per-request state. This is what the shared index buys,
and it is why the two halves of the store had to agree on node identity from the start (§1.1).

**Evidence**, topology and values together for vibrio-nj (17,645 leaves):

| budget | nodes | topology | + values | gzipped | latency |
|---|---|---|---|---|---|
| 50 | 99 | 4 KB | 7 KB | 3 KB | 2.1 ms |
| 200 | 399 | 16 KB | 27 KB | 9 KB | 3.7 ms |
| 500 | 999 | 41 KB | 65 KB | 21 KB | 6.9 ms |
| 2,000 | 3,999 | 167 KB | 256 KB | 78 KB | 26.1 ms |

Against the alternative of shipping what is needed to compute this client-side — the 776 KB tree
file plus the 621 KB stored comparison, 1,397 KB — a 500-tip slice **with** its comparison values is
**65 KB in one request, 22x less**. Adding values costs ~60% more bytes and almost no time.

### 5.2 One round trip by default, two when they help

**Decision.** `GET /api/trees/{id}/slice?compare={pair}` returns topology and values together.
`GET /api/comparisons/{pair}/slice` returns values alone.

**Rationale.** The combined form is the normal path: two panels would otherwise need four requests
per navigation step instead of two, and the values are built from the very `id` array the same
response carries, so they are aligned *by construction* rather than by agreement. The separate
endpoint earns its place for the case where the client already holds the topology and only wants to
switch metric — refetching topology to change a colour scale would be wasteful.

**Alignment is verifiable, not assumed.** The standalone endpoint re-runs summarisation, which is
deterministic, so it reproduces the same nodes in the same order. Rather than rely on that, it
returns `nodes.id` too: a client can check, or join by id if it prefers. Determinism is asserted in
its own test; this is the belt to that braces.

### 5.3 A pair is addressed by tree id, not by "left" and "right"

`?tree=vibrio-nj` rather than `?side=left`. The client is already working in tree ids — that is what
`/api/datasets` and the slice endpoints speak — and making it track which tree is nominally "left"
is an invitation to silently fetch the wrong side. Passing a tree that is not in the pair is a 400
naming both members, rather than a plausible answer about the wrong tree.

### 5.4 Absent values are `null`, in both senses

**Decision.** A node with no counterpart is served with `similarity: null` and `corresponds: null`.

**Rationale.** Two representations had to be translated at the wire boundary, and both would have
failed quietly:

* **NaN** — JSON has no NaN. Emitting one produces a document that many strict parsers reject, and
  that `JSON.parse` accepts in no browser. A test asserts the bytes contain no `NaN` and parse
  under a strict loader.
* **`0xFFFFFFFF`** — the in-store sentinel for "no correspondence" would arrive looking like a
  perfectly valid node id, four billion nodes into a tree with 35,291.

The distinction is visible to the user and worth preserving: a leaf with `corresponds: null` exists
in only one of the two trees. That is exactly what an equal/different leaf colouring keys off, and
ST 211 is the live case — served, drawn, and marked, rather than hidden.

### 5.5 What the frontend has, and what it can draw

Per node in a slice, aligned by position:

| field | drives |
|---|---|
| `similarity` 0..1, or null | the **branch colour gradient** — how much of this clade survives |
| `corresponds`, or null | **click-to-jump** to the counterpart; and for leaves, **equal/different colouring** |
| `exact` | the RF verdict — an overlay or filter, not a gradient (§2.7) |
| `true_leaf_count` | wedge size, and how much is hidden behind it |
| `truncated` | which tips can be expanded, by slicing at their `id` |

Both presentation modes the requirement named are served from one response.

### 5.6 A note on what the gradient shows that RF cannot

Visible in the first slice served. The top of the vibrio-nj tree is a caterpillar: the root's larger
child holds 17,644 of 17,645 leaves, the next 17,643, and so on. Each of those clades scores
`similarity` 0.9999 — essentially perfectly preserved — while `exact` is **false** for every one of
them, because a single leaf differs. Thirteen clades in the left tree score above 0.999 without
being identical.

This is §2.7 in miniature, on the very first screen a user would see: RF alone would paint the
entire visible backbone as "different", and the gradient is what distinguishes *99.99% preserved*
from *actually changed*.

## 6. Navigation order: where the budget spends its detail

*Code: `trees/summarise.py:divergence_priority`, `api/slicing.py`.*

### 6.1 Summarisation order is a parameter, because ordering is a backend capability

**Decision.** `?order=size|difference` on both slice endpoints. `size` expands the largest clades
first (the overview); `difference` descends towards the worst disagreement beneath each branch.

**Rationale.** The backend decides *which nodes exist* in a response — that is forced by the thesis
claim, since reduction has to precede transmission (§4.1). Ordering is the same decision: a client
cannot reorder by values it has not been sent. For a comparison tool "which clades are biggest" is
often the wrong question; "where do these trees actually disagree" is the one the user opened the
tool to ask, and only the server can answer it, because only the server holds the comparison values
at summarisation time.

This is the one place where presentation policy and the backend genuinely meet. The line held
elsewhere: the API contains no colour, scale, size or style anywhere — `similarity` is a
measurement, `corresponds` is a node id, `exact` is a verdict. What the backend owns is *what data
exists*; what it looks like remains entirely the frontend's.

**Evidence.** At a budget of 100 tips on the vibrio pair:

| order | worst similarity on screen | most-changed clades shown |
|---|---|---|
| `size` | 0.233 | 0.23 (43 leaves), 0.24 (122), 0.31 (35) |
| `difference` | **0.039** | **0.04 (51), 0.04 (47), 0.04 (45)** |

### 6.2 Choosing the divergence measure — three implemented, two rejected

**Decision.** `difference` ranks a node by `max(1 - similarity)` over its subtree: the worst
disagreement anywhere beneath it.

**Rationale and evidence.** Scored by how many of the 50 most-diverged substantial clades
(at least 20 leaves, similarity 0.04–0.23) a slice actually contains:

| priority | budget 100 | budget 200 | budget 500 |
|---|---|---|---|
| `size` (the default) | 2% | 22% | 22% |
| sum of `1 - similarity` | 2% | 22% | 22% |
| mean of `1 - similarity` | 0% | 14% | 24% |
| **max of `1 - similarity`** | **14%** | **24%** | **24%** |

* **Sum was implemented first and was wrong.** It scales with the number of nodes underneath, so it
  re-derives subtree size — rank correlation with size 0.57, and slices indistinguishable from
  `size`. This is the identical trap that §2.7's saturation sets for counting non-exact clades, and
  it was walked into anyway after being predicted; the measurement caught it, the reasoning did not.
* **Mean dilutes.** One badly diverged clade inside a large, otherwise well-matched subtree is
  averaged away and the descent never finds it — at a budget of 100 it found *nothing*.
* **Max is the natural heuristic for a greedy descent**: "the best thing reachable below here". It
  separates from `size` exactly where it matters, at tight budgets — seven times the recall at 100
  tips — and converges as the budget grows, because a generous budget reaches most things whatever
  order it visits them in.

**A methodological note worth keeping.** The first evaluation used *mean similarity of displayed
tips* and ranked `max` as the **worst** option. That measure is invalid: a matched leaf always
scores 1.0, so expanding anything at all drives the mean towards 1 and the metric rewards *not*
finding differences. Recall against a fixed target set has no such degenerate optimum. An evaluation
metric can be wrong in the same way an implementation can, and it is harder to notice because it
still produces a confident ranking.

### 6.3 Ordering changes where detail goes, and nothing else

The budget is still spent in leaves, every child still receives at least a wedge, and the
conservation invariant (§4.2) is asserted under both orderings. Priority decides *which* clades get
expanded; it cannot cause a leaf to be lost. Both slice endpoints take the same parameter and are
tested to agree node for node under `difference`, so the alignment gate (§5) holds for every
ordering rather than only the default.

## 7. Isolate metadata

*Milestone 5. Code: `isolates/`, `api/routes_isolates.py`.*

**Gate met.** Filtered compositions agree with a naive scan of the original TSV across six filter
combinations, including two-key AND queries. 147 tests pass.

### 7.1 The dominant payload, and what it costs served

Metadata, not topology, is the largest thing this backend holds: **8.4 MB** (vibrio) and **11.7 MB**
(clostridium) of TSV against 1.3 MB for both vibrio trees. Ingested it becomes **1.4 MB** and
**2.0 MB** — 6.1x and 5.7x smaller — and a request for a slice's worth of leaves returns **25 KB**.

| stage | vibrio |
|---|---|
| source TSV | 8.4 MB |
| dictionary-encoded store | 1.4 MB |
| served, per 500-tip slice | **25 KB** (2.1 KB gzipped), 3.0 ms |

That is **344x less** than loading the file, which is what the client-side claim rests on for
metadata just as §4.1 does for topology.

### 7.2 Joint tuples, not per-key counts

**Decision.** Isolates are stored as rows of dictionary-encoded columns: the row stays intact.

**Rationale.** Marginal counts cannot answer an AND query. Knowing that 254 isolates are Bangladeshi
and 30 are human-source says nothing about how many are both, and "Bangladesh or India, **and**
human source" is precisely the query a filter UI generates. Precomputed per-key histograms would be
smaller and would answer the wrong question.

**Evidence.** The gate is a naive TSV scan, run over six filter combinations including
`{Country: [Bangladesh, India], Source Niche: [Human]}` — a query no set of marginals could produce.

### 7.3 Rows are sorted by sequence type and indexed by range

The same move as the interval encoding (§1.2): sorting rows by ST makes one leaf's isolates a
contiguous run, so gathering a slice's worth of leaves is a handful of range reads rather than a
scan of 38,597 rows. The join is one-to-many — up to **312 isolates share one ST** in vibrio.

**Sequence types are strings, not integers.** The exports contain `NaN`, `-2`, `-3`, `-14`, `-15`
and `-18` where none was assigned. Parsing to integers would have thrown on ingest or, worse,
silently coerced. The index is a dictionary keyed by the label exactly as the tree carries it, so
matching against leaf labels is exact by construction.

### 7.4 Facets are selected by rule, and wide ones are kept

**Decision.** A column becomes a queryable facet unless it is an identifier by name, has fewer than
2 or more than 5,000 distinct values, or is `ST` itself. Survivors are reported with their
cardinality; `segmentable` marks those under 200 values.

**Rationale.** Rules rather than a hand-written list, so a different export still works. The
thresholds do real work on this data:

* `Uberstrain`, `Barcode`, `Data Source` — 26,629 distinct values in 26,629 rows. Dictionary-encoding
  them would store the file twice.
* `Differences` — one distinct value in both files. A facet that cannot divide anything is noise.
* `Collection Time` — empty in all 38,597 clostridium rows.
* `HC0` — 17,935 distinct values in 26,629 vibrio rows. The finest HierCC levels are identifiers in
  all but name, which is why the cardinality rule is expressed as a number rather than a name list.

Wide-but-useful columns are **kept and flagged**, not dropped: `Source Details` (1,264 values)
cannot sensibly colour a chart but can perfectly well filter one. The server reports the count and
lets the frontend decide, rather than silently withholding a column because it judged it too wide.
25 facets survive for vibrio, 29 for clostridium.

### 7.5 Three states, not two: no data, filtered out, and counted

**Decision.** Every requested leaf is answered, carrying both `total` (isolates passing the filter)
and `available` (isolates before filtering).

**Rationale.** *Measured, and not anticipated:* **3.9% of vibrio leaves and 10.9% of clostridium
leaves have no isolate rows at all** (686 and 3,043 leaves). A tree leaf without metadata is normal,
not an error. Without both numbers the client cannot tell "this clade has no data" from "your filter
excluded everything" — visually identical, and very different things. Omitting such leaves from the
response would be worse still, since the bar chart would silently lose rows.

Blanks are likewise a value, not a dropped row: 11,699 of 26,629 vibrio isolates have no
`Source Niche`, and they appear as a segment with `value: null`.

### 7.6 A filter value that matches nothing is an error

`{"Continent": ["Atlantis"]}` returns 422, not an empty result. An unmatched value and a very
selective filter produce identical output, so a typo would read as a finding. The same reasoning as
§5.4: at a boundary, make the difference between "no data" and "bad request" visible.

### 7.7 Species-keyed stores, no shared namespace

One store per species, because ST numbering restarts per species and ST 11 is a different organism
in each (§1.7). Both stores are ingested independently and neither can resolve the other's labels.

## 8. Hardening

*Milestone 6. Code: `api/errors.py`, `api/app.py`, `tests/fixtures/`, `README.md`.*

**Gate met.** Every `curl` in the README runs against a live server and returns what the README
says it does. 171 tests pass.

### 8.1 One error shape, with a code to branch on

**Decision.** Every non-2xx response carries `detail` (a sentence for a human), `code` (a stable
identifier), and optionally `hint` (the request or command that answers the question). Validation
failures get the same shape plus an `errors` array naming each bad field.

**Rationale.** A frontend has to branch on failures, and branching on prose is how clients end up
matching substrings — after which the message can never be improved. `code` is the contract;
`detail` is free to be reworded. `hint` exists because most failures here have a specific remedy:
an uncomputed comparison names the CLI command that computes it, an unknown key names the endpoint
that lists the real ones.

Validation errors were folded into the same shape deliberately. Otherwise there are two error
contracts — the application's and the framework's — and the client has to implement both.

**Evidence that it was worth doing:** converting the routes broke three tests, each of which was
asserting on a substring of prose that had moved into `hint`. They now assert on `code`, which is
what a real client should do. The tests demonstrated the problem the change fixes.

A small thing, caught by the end-to-end test: pydantic reports a field as `query.budget`, prefixing
the location it came from. The client named `budget`, so that prefix is stripped before the error
goes out.

### 8.2 A committed fixture, so the suite runs anywhere

**Decision.** `tests/fixtures/datasets/` holds a 6 KB synthetic dataset, and
`test_pipeline_end_to_end.py` runs all three offline stages plus the API against it.

**Rationale.** Every other test needs `datasets/` — 20 MB of EnteroBase exports that are not in the
repository — and skips without it. A suite that skips silently on a fresh clone is a suite that can
rot unnoticed. The fixture makes the pipeline itself testable anywhere, including in CI.

It deliberately reproduces the shapes that actually broke things, rather than being merely small:
a **unary root** (§1.4), **mismatched leaf sets** (§3.1), **sequence types with no isolates** and
isolates belonging to no tree (§7.5), **blank cells**, a **goeBURST file** the catalogue must skip
(§1.8), and a **constant column** facet selection must drop (§7.4). A fixture made only of
well-formed data would pass whatever the code did.

### 8.3 The README is executed, not just written

**Decision.** `test_readme_walkthrough.py` extracts every `localhost:8000` URL from the README and
replays it, reading the HTTP method from the `curl` line that carries it.

**Rationale.** The README is the deliverable handed to whoever writes the frontend, and a broken
example there costs someone a morning. Restating the URLs inside the test would drift from the
README just as easily as the README drifts from the code, so the test reads the document.

Two figures in the first draft were already wrong — a `hidden_leaves` count and a similarity
minimum, both written from memory rather than from output. Running the walkthrough caught both
before it was handed to anyone.

### 8.4 CORS stays permissive, and says why

Every endpoint is a read over public research data and none accepts credentials, so
`allow_origins=["*"]` with `allow_credentials=False` is the honest setting rather than a lax one.
The note in `app.py` records what must change with it if authentication is ever added — and that
browsers refuse `allow_credentials=True` alongside a wildcard origin anyway, which makes the mistake
self-announcing.

### 8.5 What the OpenAPI document now carries

`/docs` is the contract handed to the frontend author, so it states the three conventions that are
not discoverable from the endpoint list: pre-order node identity, positional payloads, and slice
conservation. Tags group the four route families, the error model is declared on every route so the
failure shape appears in the documentation rather than being discovered by failing, and the summary
opens with a request worth making first.

## 9. Metric architecture: correspondence, and the language boundary

*Settled 2026-09-21, before any native porting, because the first C++ metric written would
otherwise fix these choices in place.*

### 9.1 Clade correspondence is a shared layer, not part of each metric

**Decision.** Split the per-node output in two. A **correspondence layer**, computed once per pair,
produces `similarity` and `corresponds`. Each **metric** produces its summary scalars and,
optionally, its own per-clade verdict. `MetricResult` changes shape accordingly.

**Alternatives considered.** The current design, where each metric produces its own `SideValues`
including similarity — which is how `rf_python` works today, because RF's LCA pass yields the
Jaccard ratio from the same two numbers it already compares (§3.3).

**Rationale.** That coupling is an accident of RF, not a property of comparison. Jaccard overlap
between two clades' leaf sets, and "which clade in the other tree does this one correspond to", are
**pure set operations over two topologies**. Nothing in them is RF-specific: a triplet, quartet or
geodesic comparison of the same pair would want exactly the same gradient to colour with.

Left as it is, the correspondence search — the expensive part, and the one piece of genuinely
novel work here — would have to be written once per metric, and in each metric's language. With one
metric that is invisible; with four it is the dominant cost of adding one.

**Evidence.** `_best_matches` is **12.6 s of the 13 s** a pair takes; RF itself is 0.15 s. The
expensive component is the one that is not metric-specific. Writing it four times would also mean
four opportunities for four implementations to disagree about what "similar" means, when the whole
point of a gradient is comparability across views.

**Consequence.** A metric that produces no per-clade values at all is still fully usable — see §9.3.

### 9.2 The language boundary follows the offline/online split

**Decision.** Two mechanisms, chosen by how often the code runs:

| layer | runs | mechanism |
|---|---|---|
| parser, succinct store, correspondence/BCN | every ingest, every request | **in-process native**, bound with `nanobind` or `pybind11` |
| **metrics** | **once per pair, offline** | **subprocess**: JSON over stdio, any language |

**Alternatives considered.** In-process bindings for everything. The per-language bridges all exist
and are current — `pybind11` 3.1.0 and `nanobind` 3.1.0 (C++), `maturin` 1.15.0 with PyO3 (Rust),
`jpype1` 1.7.1 (Java), `rpy2` 3.6.8 (R), `wasmtime` 48.0.0 (anything compiled to WASM).

**Rationale.** The requirement is that metrics be writable in **any** language. There is no single
library that binds any language; there are four bridges, four build toolchains, and four ways to
fail on a deployment machine — and this project has already spent a day on one unmaintained C++
dependency that needed three patches to compile (§2.2).

The universal mechanism needs no library at all. A metric takes **seconds** per pair; process-spawn
overhead is a millisecond. So `subprocess` is not a compromise for metrics, it is the correct
mechanism — and it makes "any language" true rather than aspirational. A geodesic implementation in
Java (GTP) then needs no Java bridge, only a command line.

In-process binding is reserved for what is actually hot, and everything on that list is code written
here anyway, so there is only ever **one** bridge to maintain.

The `subprocess` metric kind was already defined and documented in `contract.py` (§3.5) and
deliberately left unwired. This is the decision that says it gets wired, and why.

### 9.3 A metric need not produce per-clade values

**Decision.** Metrics may return scalars only. The frontend loses nothing but that metric's own
overlay.

**Rationale.** Because the gradient comes from the correspondence layer (§9.1), what the client can
draw does not depend on which distance was chosen:

| the frontend shows | source | available for a scalar-only metric |
|---|---|---|
| branch colour gradient | `similarity` — correspondence | yes |
| leaf equal/different | `corresponds` — correspondence | yes |
| headline distance | the metric | yes |
| per-clade overlay | the metric, if it defines one | no |

This matters for **geodesic (BHV)** specifically, which is measured over branch lengths in tree
space rather than over topology, and produces a single distance that does not decompose per clade in
any natural way. Under the old coupling it would have been unimplementable; under the split it is a
headline number alongside a full visual comparison.

Several scalars together are also worth more than each alone: RF, triplet and geodesic reported for
the same pair say *how the measures disagree about how different the trees are*. Two trees can be
far apart topologically and close in branch-length space, and that discrepancy is a result in
itself — one that needs no per-clade decomposition to state.

### 9.4 The metric roadmap

Recorded because the requirement is plural — several metrics, each native — and the earlier reading
of it as "the same metric in two languages" was **wrong** (user, 2026-09-21). A Python and a C++ RF
remain useful as oracle and production (§Next), but that is a conformance arrangement, not the point
of the registry.

| metric | status | notes |
|---|---|---|
| **Robinson-Foulds** | implemented (Python); C++ port planned | conformance target 6,825 |
| **Triplet** | **already built and working** | `trip_treediff` / `trip_sht` ship with TreeDiff |
| **Quartet** | candidate | `tqDist` is the standard C++ implementation; unrooted, so it ignores the root; new dependency and licence to check |
| **Geodesic (BHV)** | candidate | scalar only (§9.3); standard implementations are GTP (Java) and R's `distory`, both natural `subprocess` metrics |

**Evidence that triplet is close to free.** `trip_sht` on the reconciled vibrio pair (17,645 shared
leaves) returns **427,072,406,574** in **2.3 s** — about **46.6%** of the ~9.155e11 possible triples
disagreeing. It reproduces the paper's documented example (distance 1) and uses the same parser and
representation as the RF binaries.

**Recommended order: RF, then Triplet.** Triplet costs almost nothing, gives a second genuinely
different topological signal, and — unlike RF — does not saturate on large clades (§2.7), so it is
the better candidate for a second per-clade overlay. Quartet and geodesic can wait until the
frontend's interaction model says whether it wants a second overlay or only a second number.

## 10. The split, implemented

*Code: `trees/correspondence.py`, `metrics/columns.py`, `metrics/store.py`, `metrics/contract.py`.
§9 decided this; this records what it cost and what it revealed.*

**RF unchanged at 6,825**, shared clades 10,819, both cross-checks still firing. 212 tests pass
(was 196).

### 10.1 What moved, and the proportions

`trees/correspondence.py` now holds what was never RF: pre-order leaf numbering, the subtree fold,
binary-lifting LCA, the best-match search, and the leaf-bijection validation. `rf.py` keeps the
`(a+b−2s)/2` formula, its summary keys, and Day's interval test as a cross-check.

The proportions are the argument for having done it: of ~275 lines, **~180 were general machinery
and ~95 were Robinson-Foulds**. A second metric would have copied the larger part — or reached into
a sibling plugin's private module, which the plugin-directory design exists to prevent.

The move was made by lifting the functions **verbatim** and checking the output was identical
(`similarity` 0.667 at the same node, `corresponds` the same array) before changing anything else. A
refactor that also "improves" the code cannot be checked this way.

### 10.2 RF's verdict is derived, not recomputed

`exact` is `similarity == 1.0`: Jaccard reaches 1 only when intersection equals union, which is set
equality. So the metric needs no second traversal, and — the part that matters for the native
port — **a C++ RF needs to return only a number**.

Asserted rather than assumed, on the real pair and on constructed trees where the clade sets are
enumerated directly.

### 10.3 Measured: the split does what it was for

| | vibrio pair |
|---|---|
| shared work (reconcile + correspondence) | **12.6 s** |
| RF itself | **0.1 s** |

A second metric now costs its own work and nothing else. Before, each metric recomputed the search;
`compute-pairs` also takes `--metric` repeatably now, so several metrics share one pass over a pair
rather than one pass each.

Storage, per pair: correspondence **552 KB** (8 B/node/side), RF **70 KB** (1 B/node/side).

### 10.4 `order=difference` became metric-independent

It ranks by `similarity`, which is now shared, so the priority cache is keyed by pair and side
rather than by metric — and the navigation works for a metric that contributes no per-node columns
at all. Behaviour is unchanged: worst similarity on screen at budget 100 is still 0.039 against
`size`'s 0.233, and slice conservation still holds.

### 10.5 Two things the refactor surfaced

**A caching mistake, caught while writing it.** The first version tried to load stored
correspondence instead of recomputing it. That is wrong: metrics receive correspondence in
**reconciled** indexing, while what is stored is projected onto the **stored** trees. The two are
not interchangeable, and the confusion would have produced values attached to the wrong nodes —
silently, since both arrays are well-formed. The pipeline now computes for the metric and writes the
projected form separately, and the comment says why.

**`correspondence` appeared as a metric.** `/api/datasets` listed a pair's metrics by listing its
directories, so the new sibling showed up as one. Caught by an existing test asserting
`metrics == ["rf"]`. The listing now goes through `registry_pairs.available()`, which knows the
difference — one place to be right rather than two.

### 10.6 What a metric may now return

`MetricSide` holds **named columns**, and the on-disk schema is recorded in each header rather than
hardcoded. Consequences, each covered by a test:

* a metric may declare **no columns** — the geodesic case; it stores, reads back, and slices as an
  empty mapping;
* a metric may declare **several** — a richer per-clade signal is not flattened to fit;
* a column of the wrong length is **refused at write time**, not discovered on read.

The wire follows: `ComparisonValues` carries `similarity` and `corresponds` from correspondence,
`exact` when the metric defines one, and any further columns under `columns`.

## 11. Metrics in any language, as configuration

*Code: `metrics/runners.py`, `metrics/plugins/triplet_treediff/metric.json`. §9.2 decided the
mechanism; this is what it cost and what it proved.*

**The claim is now asserted, not argued.** `tests/test_runners.py::test_triplet_is_configuration_only`
reads the plugin directory and fails if it contains anything but `metric.json`. Adding a second
metric, in another language, added **no code**.

246 tests pass. RF unchanged at 6,825.

### 11.1 What adding triplet actually took

One file. The whole of it:

```json
{
  "name": "triplet", "kind": "subprocess",
  "command": ["${native}/TreeDiff/trip_sht", "${left}", "${right}"],
  "input": {"format": "newick", "include_lengths": false},
  "parse": {"scalars": [
    {"key": "triplet", "pattern": "Triplets distance is:\\s*([0-9]+)", "type": "int"}
  ]},
  "outputs": {"columns": []}
}
```

Measured, computing both metrics in one pass over the vibrio pair:

| | |
|---|---|
| shared work (reconcile + correspondence) | 12.6 s |
| RF | 0.1 s |
| **triplet** | **2.6 s** |
| triplet distance | **427,072,406,574** — ~46.6% of the ~9.155e11 possible triples |

### 11.2 `include_lengths` is a correctness control, not a formatting option

The manifest says `"include_lengths": false`, and it must. TreeDiff infers *weighted* mode from the
first `:` it encounters and silently computes a weighted distance instead of a topological one
(§2.3). A tool that changes what it computes based on its input's incidental shape is exactly the
kind of thing a declarative contract has to be able to control, so the input spec governs it and a
test asserts both forms reach the tool.

### 11.3 Failing loudly, because the alternative is a plausible number

A subprocess metric can fail in ways a function cannot, and each is turned into an error rather than
an empty result:

| | behaviour |
|---|---|
| binary not built | refuses, naming the path and where to build it |
| non-zero exit | reports the exit code and the tool's stderr |
| output does not match the declared pattern | **fails** — a tool that changed its output format must not report nothing |
| no output in `timeout_s` | fails rather than hanging an overnight batch |
| unbuilt metric at discovery | still **listed**, marked `available: false` |

That last one matters for the frontend: a metric that exists but cannot run should be visible and
not offerable, rather than absent (looks unconfigured) or offered (produces an error when picked).

### 11.4 The offline/online split is what makes subprocess the right mechanism

A metric runs once per pair and takes seconds; process startup is a millisecond. So there is no
overhead worth avoiding, and the alternative — an in-process binding per language — would mean four
toolchains and four ways to fail on a deployment machine, against a project that has already lost a
day to one unmaintained C++ dependency (§2.2).

In-process binding stays reserved for the hot paths — parsing, the store, correspondence — which are
this project's own code, and therefore only ever one toolchain.

### 11.5 What a subprocess metric may return, and what it may not

Scalars, parsed by declared patterns. That covers every metric in view: RF, triplet, quartet and
geodesic all print a number. It is *enough* only because per-clade colouring does not come from the
metric (§9.1) — under the old contract, a tool that printed one number could not have been
integrated at all.

Structured per-clade output from a tool is **deliberately not implemented**. TreeDiff's `info` mode
is the only candidate and it prints four different formats depending on which mode fired; building a
parser for a shape nothing needs would be speculative. The gap is recorded rather than filled.

## 12. The sdsl-lite v3 spike

*Code: `native/src/spike.cpp`, `native/build.sh`. The question was whether part 2 of the plan is
viable at all; §2.2 recorded that the GPL-3.0 original needed three patches to compile here.*

**It is viable, and considerably easier than expected.**

### 12.1 v3 is header-only, which removes the whole class of problem

`add_library(sdsl-lite INTERFACE)` — there is no library to build. No CMake step, no `libsdsl.a`, no
compiler-detection bug mistaking Apple clang for MSVC, no unmaintained typo in `louds_tree.hpp`.
`native/build.sh` is **one `clang++` invocation over one source file**, against
`native/build_treediff.sh`'s five patches. It compiled first attempt with `-Wall` and no warnings.

That difference is worth more than the licence change on its own: it is the maintenance a PHYLOViZ
merge would otherwise inherit (§2.2).

### 12.2 The operations agree with the columnar store, on every node

The spike implements the operations TreeDiff added to sdsl's GPL header — reimplemented from stock
v3 primitives, not copied — and checks each against the existing implementation:

| | vibrio-upgma | vibrio-nj | clostridium-upgma |
|---|---|---|---|
| nodes checked | 35,291 | 35,289 | 55,923 |
| `preorder` / `select` | ✓ | ✓ | ✓ |
| `cluster_size` vs the interval encoding | ✓ | ✓ | ✓ |
| `is_leaf` | ✓ | ✓ | ✓ |
| `num_leaves` vs the `leaf_count` column | ✓ | ✓ | ✓ |

**Zero mismatches.** `lca` spot-checked against hand-worked cases, including the ancestor-of case
that `double_enclose` handles differently from a naive reading.

**One bug, found by the cross-check rather than by reading either implementation.** `num_leaves`
was wrong for every leaf: a leaf is the pattern `()` == `10`, sdsl's rank counts patterns wholly
before its argument, so the closing position must be passed as `find_close(i) + 1`. TreeDiff's
vendored header omits the `+1` against its own indexing. The convention is not transferable between
the two, and copying the expression would have produced a representation that reported zero leaves
under every tip — while passing any test that only checked it loaded.

### 12.3 Space: the honest number is ~4x, not 74x

Topology alone is **0.34 B/node** succinct against **14.00 B/node** columnar — 41x, or 74x measured
against the whole columnar store. **That is the wrong number to quote**, and worth stating plainly
because it is the one that leaps out of the measurement: the succinct form holds *no labels and no
branch lengths*, and both must be served.

Like-for-like, counting what a store must hold to serve rather than only to compare:

| | B/node | |
|---|---|---|
| columnar, as built | 24.70 | |
| succinct topology | 0.34 | replaces 14.00 of columns |
| + branch lengths (f32) | 4.00 | required either way |
| + labels, as stored today | 6.69 | required either way |
| **succinct, same duties** | **11.02** | **2.2x smaller** |
| + labels narrowed to u32 ST ids | 2.00 | possible, since ST ids are integers |
| **succinct + narrowed labels** | **6.34** | **3.9x smaller** |

**§2.1 predicted ~4x like-for-like. Measured: 3.9x.** The prediction holds, which is a useful check
on the reasoning that produced it — and the 74x figure would have quietly inflated a thesis claim by
an order of magnitude.

### 12.4 Time: the trade is real and in the expected direction

`num_leaves` over all 35,291 nodes: **3.2 ms** succinct against **0.2 ms** columnar — because the
columnar store *holds* the answer while the succinct one *computes* it. Sixteen times slower in
relative terms, and irrelevant in absolute ones: a 500-node slice is ~0.05 ms either way, against a
50 ms budget.

This is the paper's own reported trade-off — space against time — reproduced on a dataset it did not
use, which is the thesis result §2.1 anticipated.

### 12.5 What this unblocks, and what it does not

Steps 6–9 are viable: the primitives are present, correct, fast enough, and permissively licensed.

What the spike does **not** show, and what remains genuinely new work: the **serialisation**
(TreeDiff has none at all, so there is no precedent to copy), the C++ Newick parser, and the
correspondence search — which is the expensive part and has no counterpart in TreeDiff.

## 13. The native Newick parser

*Code: `native/src/newick.hpp`, `trees/native.py`. Gate: leaf counts match, ingest no slower.*

**Gate met, and then some.** Leaf counts 17,646 / 17,645 / 27,962 exactly, every column identical to
the Python parser, and ingest **17–19x faster**.

| tree | Python | C++ |
|---|---|---|
| vibrio-upgma | 85 ms | **5 ms** |
| vibrio-nj | 99 ms | **5 ms** |
| clostridium-upgma | 136 ms | **8 ms** |

For scale: phylo.io parses the first of these in **945 ms**, in the browser, before it can draw
anything.

### 13.1 Written new, not ported

TreeDiff's parser was read closely (§Next) and deliberately not reused. It takes a `FILE*`, discards
every label once it has built its correspondence map, is structurally a two-tree routine — the
second parse depends on state the first left behind — grows its bit vector one parenthesis at a time
(**O(n²)**, very likely the dominant cost in its reported parse times), and **does not skip
whitespace**, so a pretty-printed Newick parses wrongly and silently.

This one takes a string, keeps labels and branch lengths, handles one tree at a time, reserves once
rather than growing per node, and skips whitespace. It also emits the balanced-parentheses string
alongside the columns, which is what the succinct store will hold.

### 13.2 Checked against the Python parser, not against itself

Correctness is established by **agreement, column for column**: `parent`, `subtree_end`, `depth`,
`leaf_count`, `branch_len` (including which entries are NaN), and `labels`. On all three real trees
and on eleven constructed cases chosen for where implementations actually differ — quoted labels,
doubled-quote escapes, absent lengths, whitespace, pretty-printing.

That is a stronger check than a test suite written for the C++ alone, because the Python parser was
already validated independently: leaf counts against a regex scan of the source files, and RF
against the reference implementation.

### 13.3 The extension is optional, and that is load-bearing

`trees/native.py` loads it **by path** if present, returns `None` if not, and every caller falls
back. Nothing imports it directly.

This is not defensive habit. The extension is gitignored, needs a C++ compiler, and is not required
for correctness: every native component has a Python counterpart that produced the numbers reported
here. A machine with no compiler — a grader's laptop, a minimal container, the school server — runs
the entire backend from `uv sync` alone.

**Verified both ways**: 271 tests pass with the extension, 248 pass and 23 skip without it. The
skips are the native-specific tests; nothing else changes behaviour. A stale extension built for
another interpreter is caught and ignored rather than taking the process down.

### 13.4 Two bugs the corpus check caught

Neither would have failed a test written against the C++ in isolation.

**Label whitespace.** The first version kept surrounding whitespace inside unquoted labels, so
`( A , B )` yielded labels `" A "` and `" B "`. Every structural column was correct; only the names
were wrong — and a label set that is quietly wrong is what breaks the leaf bijection two milestones
later, as a mismatched-leaf-set error nobody can explain.

**Malformed branch lengths.** `std::stof` throws where Python's `float()` was already being caught.
Left unhandled, one bad length in a 900 KB file would abort ingestion instead of becoming NaN, which
is what the Python parser does and what §1.3 decided.

## 14. The succinct store

*Code: `trees/succinct_store.py`, `native/src/bp_tree.hpp`. Gate: slices identical to the columnar
store.*

**Gate met.** Slices are identical at budgets 1, 2, 7, 25, 100, 500 and 2,000, from the root and
from a wedge, on all three trees — field for field, not merely equivalent. 297 tests pass.

| | columnar | succinct | |
|---|---|---|---|
| vibrio-upgma | 851 KB | **377 KB** | 2.3x |
| vibrio-nj | 851 KB | **377 KB** | 2.3x |
| clostridium-upgma | 1,355 KB | **604 KB** | 2.2x |

§12.3 predicted 2.2x for "succinct, same duties" — labels still stored as strings and offsets. The
3.9x figure needs labels narrowed to u32 sequence-type ids, which is not done.

**Slice latency is unchanged**: 6.7 ms succinct against 7.5 ms columnar at budget 500. The space
saving costs nothing at serving scale, because a slice touches a few hundred nodes and both paths
are bounded by Python call overhead rather than by the lookup.

### 14.1 The summariser had to stop taking columns

`Summariser` materialised `subtree_end`, `leaf_count` and `branch_len` as whole arrays. For the
columnar store that is free; for this one it would mean **decompressing an entire tree to serve a
few hundred nodes of it** — precisely inverting the point.

It now asks per node — `subtree_end_of(i)`, `leaf_count_of(i)`, `branch_len_of(i)` — and both stores
implement that interface. This is what makes the equivalence test possible at all: one summariser,
two stores, compared output.

Done as its own change, with the full suite green before anything succinct existed, so a later
difference could not be attributed to it.

### 14.2 Only the bit vector is serialised

Rank and select support are **derived**, so storing them would be storing a cache. They cost ~1 ms
to rebuild for 35k nodes, once per process, against a file roughly four times smaller.

TreeDiff has no serialisation at all — it rebuilds from Newick on every invocation — so there was no
precedent here to follow or to diverge from.

### 14.3 A C++ trap worth recording

sdsl's rank/select supports hold a **pointer** to the bit vector they index. The implicitly-generated
copy and move constructors copy that pointer, leaving the support aimed at the source object's
vector — which is then destroyed. The structure looks valid and reads freed memory.

It surfaced as an assertion inside `int_vector` the first time a *loaded* tree was queried, which is
the lucky outcome; the unlucky one is plausible-looking garbage. `BpTree` now writes out all four
operations and re-aims the supports with `set_vector`.

This is the kind of thing that makes "vendor their header" look cheaper than it is: the trap is in
the library's ownership model, not in any one implementation, and it is invisible until an object
crosses a function boundary.

### 14.4 What is stored where, and why it is split

The succinct structure holds **topology**. Labels and branch lengths sit beside it as ordinary
columns, because they are data it has no notion of and the API must serve them. That split is the
whole reason the honest space figure is 2.2x rather than the 41x topology-alone number (§12.3) —
worth restating here, because this is the file where someone would look for it.

## 15. Native correspondence

*Code: `native/src/correspondence.hpp`. The expensive half — 12.6 s of the 13 s a pair took — and
the piece every metric shares.*

**13x faster on the real pair, and bit-identical.** 304 tests pass.

| pair | Python | native | |
|---|---|---|---|
| vibrio-upgma vs vibrio-nj | 12.8 s | **0.95 s** | **13x** |
| clostridium vs vibrio (cross-species) | 15.0 s | 11.5 s | 1.3x |

### 15.1 An exact pruning bound, not a faster loop

The Python version scores every target clade against every source clade. The native version does
the same search with a bound that excludes candidates which *provably* cannot win. For a source
clade of size `a` and a target clade of size `c`,

    Jaccard <= min(a, c) / max(a, c)

because the intersection cannot exceed the smaller set. So once something has scored `best`, only
clades with `c` in `(a * best, a / best)` can beat it. Target clades are visited nearest-size-first,
and the window tightens every time `best` improves. The LCA seeds it for free, since the LCA
contains the whole source clade by construction.

This is exact — it prunes what cannot win, not what looks unlikely — and that is asserted against an
exhaustive scan written independently of both implementations, so a shared misreading of the bound
would surface.

### 15.2 The speedup depends on the pair, which is worth stating

| pair | mean clade similarity | speedup |
|---|---|---|
| vibrio-upgma vs vibrio-nj | 0.862 | 13x |
| clostridium vs vibrio | 0.224 | 1.3x |

A high `best` closes the window to clades of nearly the same size; a low one leaves it open. Two
genuinely related trees prune hard; two unrelated ones — and a cross-species pair is exactly that,
99.1% of labels colliding by coincidence (§1.7) — barely prune at all, and the native version falls
back to being ordinary C++ against vectorised numpy.

**13x is therefore the number for the comparison this tool is for**, and 1.3x is the floor. Quoting
the first without the second would be describing the best case as the typical one.

### 15.3 Two bugs, both invisible in the scores

`similarity` was bit-identical from the first working version. `corresponds` was not, and neither
cause could have been found by looking at the numbers — the scores agreed throughout.

**Ties had no rule.** Where several clades match equally well — 1,148 nodes on the vibrio pair —
numpy's `argmax` takes the lowest index and the native search took whichever it reached first. Both
answers are equally good and the disagreement is still a defect: it would make the extension a
*behaviour* change rather than a speed one, and the fallback observably different from the fast
path. Ties now break on lowest node index in both.

**The window bound was strict where it had to be inclusive.** A clade that *ties* with the current
best sits exactly on the boundary — its intersection is the whole smaller set, so `c == a / best` —
and `<` excluded precisely the ties, including ones with a lower index than the winner. Changing
`<` to `<=` fixed it. This had to be reasoned about rather than measured, because every score was
already correct.

### 15.4 What this means for step 9

RF now costs **0.1 s** against correspondence's 0.95 s, and derives its entire per-clade output from
it (§10.2). A native RF would optimise under 10% of a pair, and under 1% before this step.

So the remaining native work is not a port. The useful thing is an **independent** implementation to
check against — TreeDiff's `rf_postorder`, already built, addable as a subprocess metric with no
code (§11). That buys verification by different code over a different representation, which is what
three wrong RF implementations (§2.5) suggest is worth having.

## 16. Step 9, changed: verification instead of a port

*Code: `metrics/plugins/rf_treediff/metric.json`.*

The plan's step 9 was "RF in C++, checked against 6,825". **That work is no longer worth doing**, and
saying why is more useful than doing it.

After the correspondence split (§10) RF derives its entire per-clade output from `similarity == 1.0`
and contributes one number. After native correspondence (§15) a pair costs 1.1 s of shared work and
**0.1 s of RF**. Porting it would optimise under 10% of a pair — and under 1% before step 8.

What *is* worth having is an **independent** implementation. Three of the five RF implementations
examined for this project return wrong answers on real input, all silently (§2.5, and *Corrections*).
Agreement between two implementations that share no code is the only evidence available that neither
is wrong in a way the other shares.

**So step 9 became a `metric.json`.** TreeDiff's `rf_postorder` is already built and was already the
conformance oracle; registering it makes the check standing rather than something run by hand once.

    vibrio-nj__vibrio-upgma   rf           rf=6,825    0.1 s   (ours, derived from correspondence)
    vibrio-nj__vibrio-upgma   rf-treediff  rf=6,825    0.4 s   (TreeDiff, succinct representation)

Different authors, different algorithm, different representation, same answer — now asserted on the
paper's own example, on constructed pairs including caterpillars, on the real pair, and on the
self-comparison control that exposed two defects elsewhere.

`rf_postorder` rather than `rf_nextsibling`: the latter recurses once per tree level, and these
trees are 604 deep.

**Licensing is unchanged by this.** TreeDiff runs as a separate process and nothing links it, so the
GPL-3.0 obligation does not reach this MIT repository (§References and provenance). Registering it
as a metric is running a program, which is what the subprocess kind exists for.

### The native work, in proportion

| | before | after | |
|---|---|---|---|
| Newick parsing (per tree) | 85–136 ms | **5–8 ms** | §13 |
| correspondence (per pair) | 12.6 s | **0.95 s** | §15 |
| RF (per pair) | 0.1 s | 0.1 s | not ported, deliberately |
| tree storage | 24.7 B/node | **~11 B/node** | §14 |

The parts that were worth making native were the parts that were slow. RF never was.

## 17. Scaling, measured — and the search parallelised

*Code: `native/src/correspondence.hpp`, `native/src/module.cpp`, `config.threads()`.*

### 17.1 Where a comparison's time actually goes

Measured on pairs built by nesting relabelled copies of the real vibrio trees, so the shape stays
deep and unbalanced rather than randomly balanced — which matters, because the pruning bound
(§15.1) depends on shape:

| leaves | nodes | parse | reconcile | **correspondence** | rf |
|---|---|---|---|---|---|
| 17,645 | 35,289 | 0.04 s | 0.12 s | **0.92 s** | 0.07 s |
| 35,290 | 70,579 | 0.08 s | 0.24 s | **3.39 s** | 0.12 s |
| 70,580 | 141,159 | 0.16 s | 0.47 s | **12.92 s** | 0.24 s |
| 141,160 | 282,319 | 0.32 s | 0.95 s | **51.88 s** | 0.48 s |
| 282,320 | 564,639 | — | — | **207 s** (568 MB) | — |

**Correspondence is O(n²) and is essentially all of it.** Four doublings confirm the shape: twice
the leaves, ~3.8x the time. Everything else is linear and together under 2% at 282k leaves.

**The native port (§15) bought a constant, not a shape.** 13x faster, still quadratic. Worth
stating plainly because it is the intuitive mistake: a language change cannot fix an algorithm.

### 17.2 Robinson-Foulds does not need any of it

| nodes | RF via Day's interval test | correspondence |
|---|---|---|
| 35,289 | 0.07 s | 0.92 s |
| 141,159 | 0.24 s | 12.92 s |
| 564,639 | **0.95 s** | **207 s** |

RF is O(n) and scales flat. What costs is the **gradient** — "how much of this clade survives and
where did it go" — which RF has no need of and the frontend colours with. `rf.py` already carries
Day's test as a cross-check (§3.2), so a distances-only mode would be nearly free.

**Decided against** (user, 2026-09-22): one code path is worth more than the saving. No pair is
ever half-computed, and the API never has to represent one.

### 17.3 Parallelised: 5.5x, and bit-identical

Each source clade's search is independent — shared read-only inputs, its own scratch buffer, two
output slots nobody else touches.

| leaves | nodes | before | after | |
|---|---|---|---|---|
| 17,645 | 35,289 | 0.92 s | 0.28 s | 3.2x |
| 70,580 | 141,159 | 12.92 s | 2.34 s | 5.5x |
| 141,160 | 282,319 | 51.88 s | 9.06 s | 5.7x |
| 282,320 | 564,639 | **207 s** | **37.97 s** | **5.5x** |

On 10 cores, 4 of them performance. The gain is 3.2x at small sizes and 5.5x at large: at 35k nodes
the single-threaded Python preparation around the search is 15% of the total, and by 565k nodes it
is 2%. Amdahl's law, visible in a table.

Two things the implementation turns on:

* **Dynamic scheduling.** Clade cost varies by three orders of magnitude — a 2-leaf clade against
  an 8,441-leaf one — so threads pull 64-index chunks from an atomic counter rather than taking
  equal blocks, which would leave most of them idle behind whoever drew the large clades.
* **Releasing the GIL.** Without it the workers serialise on it and the pool is *slower* than the
  single-threaded loop.

**The gate is determinism, and it is tested rather than argued.** The same pair at 1, 2, 3, 8 and 16
threads is bit-identical in both `similarity` and `corresponds`, on constructed trees and on the
real pair. It should be — index *i* depends on no other index and ties break within one iteration —
but reasoning about determinism instead of testing it is how race conditions ship.

### 17.4 Other languages were weighed for this, not just other schedulers

`best_matches` touches no sdsl: nine plain arrays in, two out, run once per pair offline. Unlike the
succinct store it has no commitment to C++ and could even be a subprocess.

* **Virtual threads (Loom) and coroutines (Kotlin)** solve *blocking*, not computation. A parked
  task releases its carrier thread; this loop never parks — no I/O, no locks, nothing to yield on.
  They would be pinned to a carrier pool sized to the core count, giving the same parallelism plus
  overhead. **CPU-bound work is capped by physical cores in every language.**
* **Rust with `rayon`** was the strongest alternative: work-stealing handles the clade-size
  imbalance better than hand-rolled chunking, and memory safety rules out the class of bug in §14.3.
* **Java/Kotlin as a subprocess** is viable — JVM startup and serialising a few MB are noise against
  200 s.

**C++ was kept because it already existed and was already verified** bit-identical to the Python
reference and to an independent exhaustive scan. A rewrite re-opens that verification for a
constant-factor gain threading already delivers, and none of the alternatives changes O(n²).

Java and Kotlin remain usable for **metrics**, which the subprocess contract accepts in any language
— GTP, a geodesic implementation, is Java and would need no code at all.

### 17.5 Where this leaves the ceiling

At 565k nodes a pair is **38 s**; extrapolating the quadratic, 1M nodes is ~2 min and 2M ~8 min.
Comfortable for offline work.

Two caveats worth carrying: the pruning weakens on **dissimilar** trees (1.3x rather than 13x,
§15.2), so a badly-matched large pair costs several times these figures; and parallelism is a
constant factor, so it buys roughly **one doubling** of tree size and no more. Beyond that the
remaining lever is the algorithm — bottom-up overlap accumulation with small-to-large merging —
which is recorded as deferred, not dismissed.

## 18. Persistence: a module owns its storage, the API is the contract

*Decided with the supervisors, 2026-09-22. One suggested PostgreSQL; the other that it should be
"a base de dados que mais for conveniente", since "o ponto de integração com o PhyloViz será por
meio da FastAPI bem definida" and "todos os módulos do PhyloViz 3.0 [têm] como requisito serem
desacopláveis dos restantes".*

### 18.1 The integration point is the API, so storage is internal

**Decision.** This module owns its own persistence. No other module reads its files; the FastAPI is
the only contract. Storage is therefore an implementation choice, revisable without coordination.

**Rationale.** This is *database-per-service*, and the reasoning is that a shared schema is a worse
coupling than an API, not a lesser one: it is invisible, unowned, and prevents either side from
deploying independently. A module that brings its own store is **more** decoupleable than one
requiring a shared database, which is what the modularity requirement asks for.

That also dissolves the disagreement rather than settling it. PostgreSQL is a sound choice *when it
is already part of the platform* — an operational convenience. It is not an architectural
requirement, and nothing in this module's design has to commit either way.

**Evidence that the seam is real, not asserted.** In §14 the columnar store was replaced by a
structurally different succinct one — balanced parentheses over a bit vector, computing what the
other held — and the API, the summariser and every endpoint were **unchanged**, producing
**byte-identical slices** at seven budgets, from the root and from a wedge. The API touches no file
directly; the summariser needs four methods (`subtree_end_of`, `leaf_count_of`, `branch_len_of`,
`label`). Two working stores behind one unchanged interface is a demonstration, where most
architecture writing offers a diagram.

### 18.2 The store holds no system of record, which is what makes this cheap

**Confirmed with the user (2026-09-22): there is no update path after precompute.** Everything in
`store/` is derived from `datasets/` and reconstructed by `phylodelta build-all`. It is a **cache, not
a database**.

Owning your persistence normally means owning backup, migration and durability. Here:

| | |
|---|---|
| backup | `cp -r`, or nothing — re-run `build-all` |
| migration | every store writes a `FORMAT_VERSION`; a reader refuses a mismatch rather than misreading old bytes |
| durability | no unique state to lose |
| deployment | `uv sync` and a directory — no service, no credentials, no schema |

**This invariant is load-bearing and is recorded because it is otherwise implicit.** The moment
anything is written at runtime — an uploaded tree, a saved annotation, a session — the store holds
data that exists nowhere else, and the full operational burden of the pattern arrives with it:
real backups, migrations, concurrent writes, and a reason to want a database. Revisit this section
before adding the first write.

### 18.3 Where a database would fit if one were wanted

The data has three shapes, and "PostgreSQL or not" is the wrong granularity for all three at once:

| | shape | access | verdict |
|---|---|---|---|
| tree topology, correspondence, metric columns | flat arrays, 3.9 MB now, ~30–50 MB per pair at 500k nodes | *"entries 4,812 to 5,311 of six columns"* | **keep on disk** — that is a memcpy from an mmap (6.6 ms per slice); in SQL it is a query to plan, execute and serialise, and as `bytea` it is a filesystem with extra steps |
| isolate metadata | 26,629 rows x 25 facets | filter by AND/OR across facets, group-count by one | **the genuine candidate.** What is built is a hand-rolled column store for exactly the query SQL is good at (3.0 ms for 500 leaves), but it answers only anticipated queries |
| catalogue | which trees, pairs and metrics exist | listed per request | **would help at scale** — currently a directory scan, fine for three trees, noticeable at three hundred |

The common landing place for this shape is relational metadata pointing at array files. Not needed
now; cheap to adopt later precisely because of §18.1.

### 18.4 API versioning follows from the API being the contract

Routes moved to `/api/v1`. Not a commitment to maintaining two versions — a reservation of the
ability to, which cannot be retrofitted once a consumer's client is in production. The costs are
asymmetric: a prefix now, against coordinating a breaking change with another team later, or never
changing a response shape again.

Path rather than header, because whoever integrates this will be reading logs and running `curl`,
and a path segment lets `/v1` and `/v2` run side by side through a migration.

The policy is stated in the OpenAPI description, where an integrator will actually look:

* **not breaking** — a new endpoint, a new field, a new metric, a new per-node column. This is why
  metric outputs are *declared* (§9.1) rather than fixed: adding one is additive by construction.
* **breaking** — removing or renaming a field, changing what one means, and above all **changing
  what a node id denotes**. `id` is the join key across topology, comparison values and isolate
  composition, so a client holding ids across such a change would silently misalign rather than
  fail.

The same discipline already exists one layer down: each store's `FORMAT_VERSION` is checked on
read. The API deserved it too.

## 19. From a precomputed catalogue to a multi-tenant service

*Requirements given by the user, 2026-09-23. Recorded before design, because they invalidate an
invariant §18 rests on and nothing should be built on the old assumption by accident.*

### 19.1 What was settled

| question | answer |
|---|---|
| Are trees uploaded by users, or ingested by an operator? | **Uploaded.** Users supply the trees *and* their isolate data. |
| Is there authentication? | **Yes**, and each user's datasets are their own. |
| How large may an upload be? | "Depends on what the frontend can upload" — which means **unbounded from our side, so the limit must be ours**. |
| Do results outlive the session? | **Yes.** |
| Do the vibrio/clostridium datasets stay shared? | **No — everything is user-owned.** |

### 19.2 What this invalidates

**§18.2's read-only invariant is dead.** It said the store holds no system of record: everything
derived from `datasets/`, rebuildable by `build-all`, backed up with `cp -r` or not at all. A user's
uploaded tree and their computed comparison exist **nowhere else**. Backup, durability and migration
become real obligations rather than conveniences.

**A database is now required, not an operational convenience.** §18.3 said PostgreSQL would be right
*if already on the platform*. Users, ownership, uploads, job state, quotas and expiry are mutable,
relational and concurrently written — exactly what a database is for. The split from §18.3 still
holds: **a database for identity and job state; flat files for the bulk arrays.** Nothing about
uploads makes SQL a good home for 40 MB of node columns.

**Eight of the ten endpoints become authorisation decisions.** Only `/health` and `/metrics` are
genuinely global. Slices, comparisons, isolate queries and `/datasets` all currently serve any data
to anyone. Ownership is not a bolt-on; it is a parameter threaded through every read path.

**Tree identity must become opaque.** Ids are `{species}-{method}` derived from the filename
(`catalogue.py`), so the second user to upload `vibrio-upgma-tree.nwk` would overwrite the first.

**Storage grows without bound.** Persistent results plus uploads sized by the client means quotas
and retention are decisions someone must take. For scale: a 500k-leaf Newick is ~25 MB, an isolate
TSV 12 MB, and a large pair commits the server to minutes of CPU — so the cap protects the CPU as
much as the disk.

### 19.3 What survives, which is most of the work

Parsing, canonicalisation, reconciliation, correspondence, the metric plugin system, both tree
stores, the comparison store, slicing, node identity, the whole read surface of the API, and all 320
tests. Unchanged.

What is needed is a **layer around** it — identity, ownership, uploads, jobs, quotas — not a
rewrite. The stores simply get written per user instead of per deployment.

### 19.4 `build-all` is demoted, not deleted

With every dataset user-owned there is no global catalogue, so the `datasets/` → `build-all`
pipeline stops being part of the product. It remains:

* how the test suite builds a real store,
* how the measurements throughout this record were produced,
* and how anyone evaluates the system locally without uploading anything.

Recorded so its continued existence is understood as deliberate rather than vestigial.

### 19.5 Identity is undecided, and is designed around rather than waited on

Whether PhyloDelta validates a token issued by PhyloViz, or runs its own accounts, is **not yet
settled with the supervisors**.

It need not block design. Everything downstream needs one thing: *which user is this request for*,
as an opaque id. Putting that behind a single dependency means the eight endpoints consuming it do
not care where it came from, and the source can be swapped without touching them.

The interim assumption is **PhyloViz owns identity** — PhyloDelta verifies a token and stores an
opaque subject id, never a password. It is the smaller commitment, the easier one to replace, and
the one consistent with modules being decoupleable: identity is a platform concern, and duplicating
it per module — along with password handling, reset flows and session management — would be
duplicating a security surface, not just code.

### 19.6 Still open

* **Upload limits.** Ours to choose, since the client will not impose them. They bound CPU as well
  as disk.
* **Quotas and retention.** Results persist; storage does not shrink on its own.
* **Sharing is deferred to future work** (user, 2026-09-23). Datasets are private to their owner;
  there is no mechanism for one user to show another a comparison.

  Deferring costs nothing **provided the store path does not encode the owner.** With files at
  `store/trees/{uuid}/` and ownership held as a database column, adding sharing later is one new
  table and no data movement. With files at `store/users/{user_id}/trees/{id}/`, it means copying,
  symlinking or an indirection layer — the layout would have assumed a single owner forever.

  So: **owner in the database, never in the path.** That is the whole cost of keeping the option,
  and it is worth paying now.
* **Computation on request.** A pair is seconds to minutes; no HTTP request survives that, so this
  needs a job queue and a status endpoint. `proxy_read_timeout 600s` in the deployment is a stopgap,
  and is marked as one.

## 20. Ownership, and the seam that decides who is asking

*Code: `db/`, `api/identity.py`. First step of §19, chosen because it is needed whichever way the
identity question resolves.*

**334 tests pass** (was 320), and the suite still passes without the native extension.

### 20.1 A database, for the half that is relational

`SQLAlchemy` over SQLite by default, PostgreSQL by `PHYLODELTA_DATABASE_URL`. The split §18.3
described now applies: **the database holds ownership and job state; the bulk stays in flat files.**

Two things it deliberately does **not** hold:

* **A users table.** Whether identity comes from a PhyloViz token or local accounts is undecided
  (§19.5), so `owner_id` is an opaque string with no foreign key. The table does not need to know.
* **Tree metadata.** Leaf counts, depth, species and method stay in each store's `meta.json`, which
  remains authoritative and self-describing — a store directory can still be read without the
  database. The row holds ownership and a pointer. Two sources of truth for one fact is how they
  drift.

Adding SQLAlchemy preserves the property worth keeping: SQLite is stdlib and SQLAlchemy is a pure
wheel, so the backend still runs from `uv sync` and a directory with **no service to install**.

`create_all` is enough while the schema is young and the data rebuildable. Once uploads exist there
is user data to carry across a change, and this needs a migration tool — recorded in the module
rather than left to be discovered.

### 20.2 Owner is a column, never a path

`store_path` does not contain the owner id, and a test asserts it. That is the whole cost of keeping
sharing (§19.6) a new table rather than a data migration, and it is paid now because it is free now.

### 20.3 One answer-site for "who is asking"

`api/identity.py` is a single dependency returning an opaque owner id. Three modes:

| `PHYLODELTA_AUTH` | behaviour |
|---|---|
| `none` (default) | everything belongs to one fixed owner — what the current single-operator deployment is |
| `header` | owner read from a header, trusted as given. **Not authentication**; it makes multi-tenant behaviour testable and lets a frontend be built before identity is settled |
| `token` | the intended production mode. **Deliberately unimplemented**: returns 501 |

That last is the decision worth defending. A token verifier that does not verify is worse than an
honest error, because it looks like security — and someone would eventually ship it. The error says
what is undecided and what to do meanwhile.

Because the eight endpoints that need an owner take it from this dependency, resolving §19.5 changes
this module and nothing else.

### 20.4 `/datasets` is answered from the database, not a directory walk

It now lists **an owner's** datasets. That also retires the cost noted in §18.3: the endpoint was
rebuilding the catalogue per request by scanning directories and decoding every tree's leaf labels
to measure pair overlap — 114 ms cold for three trees, and pairs are quadratic.

A recorded dataset whose store is missing is **skipped, not fatal**. A partial ingest should not
hide every other dataset behind an error; the row's `status` is where that belongs.

### 20.5 A bug this uncovered, which was silently corrupting test isolation

The first version cached one engine globally, and `database_url()` derived from `config.STORE_DIR`.
So `ingest_trees(store_dir=tmp)` wrote **stores to the temporary directory and ownership rows to the
real database**.

Nothing failed. The tests passed — by reading ids from the developer's real database that happened
to match the ones the fixture had just built. The symptom would have arrived much later, as a test
run that quietly mutated real data.

The fix makes the invariant structural rather than remembered: **engines are cached by URL**, so
pointing at another store yields another database, and `using_store()` scopes the offline commands
so stores and their ownership rows land together. Both are asserted:
`test_pointing_at_another_store_yields_another_database` and
`test_the_database_lives_beside_the_store_it_describes`.

The general shape is worth noting, because it recurs: *a cache keyed by nothing is a cache keyed by
the first caller.*

## 21. The upload unit is a comparison, not a dataset

*User, 2026-09-23: "a single upload with both trees and respective metadata (typing data)".*

### 21.1 What that decides

```
POST /api/v1/comparisons            (multipart)
  left_tree        required   .nwk
  right_tree       required   .nwk
  left_isolates    optional   .tsv
  right_isolates   optional   .tsv    omit when both trees are one species
  name             optional   display label

-> 202 Accepted   {"id": ..., "status": "pending"}
```

Omitting `right_isolates` means the left file covers both, which handles same-species and
cross-species uploads without a mode flag to get wrong. Both are optional because a tree with no
typing data is already a case this backend handles — 3.9% of vibrio leaves and 10.9% of
clostridium's have no isolate rows (§7.5), so "no metadata" is a supported state rather than a
missing input.

### 21.2 Consequences

**The `Comparison` row exists from the moment of upload**, in `pending`. A client has something to
poll before anything has been computed, and the id it is given at upload is the id it keeps.

**One transaction, or none.** A half-ingested bundle is useless: a comparison needs both trees, and
a tree without its pair cannot be compared with anything. So the bundle lands whole or leaves
nothing behind, and a failure is a `failed` status with a reason rather than orphaned rows and a
directory of fragments.

**Trees remain individually addressable.** They are *created* as a bundle and owned together, but
`/trees/{id}/slice` still serves one. The bundle is how they arrive, not how they are read.

**Bundles are large.** Two 25 MB Newick files plus two 12 MB TSVs is ~75 MB in one request. nginx is
already at `client_max_body_size 300m`; the backend must **stream to disk rather than buffer**, or a
handful of concurrent uploads exhausts memory. This is the first place where the upload limit
(§19.6, still ours to choose) protects memory rather than just disk.

### 21.3 What this model gives up, deliberately

Comparing A with C later means **re-uploading A**. There is no library of previously uploaded trees
to pair from.

That is a real cost — duplicate storage, duplicate ingestion — and it is the right trade for a tool
whose session is "here are my two trees". Recorded so it is understood as a choice. Reversing it
means allowing a comparison to reference existing dataset ids instead of files, which the model
already permits: `Comparison` holds two dataset ids and does not care how they arrived.

## 22. Every data endpoint is owner-scoped

*Code: `api/access.py`. Second step of §19. 347 tests pass.*

**8 of 10 endpoints now require an owner.** The two that do not — `/health` and `/metrics` — serve
nothing owned, and a test asserts that the set of unscoped endpoints is exactly those two.

### 22.1 Two properties the checks are shaped around

**"Not yours" and "does not exist" return the same 404, with the same code.** Distinguishing them
would let anyone discover which ids exist by probing, which is a disclosure even when the data
behind them stays unreachable. Asserted directly:
`test_a_strangers_404_is_indistinguishable_from_a_missing_one`.

**Errors do not enumerate what exists.** The isolate 404 used to list the available species —
genuinely helpful when there was one operator, and a leak once datasets are owned. It now points at
`/datasets`, which answers the same question scoped to the caller. The test that asserted the old
behaviour was rewritten to assert the new one, and a broader test checks that no error mentions
another owner's data.

Ownership is also checked **before the store is opened**: a reader builds memory maps and decodes
labels, and doing that for a dataset the caller cannot have is both wasted and a way to tell the two
404s apart by timing.

### 22.2 A comparison is owned by owning both its trees

A pair id names two datasets, so `pair_or_404` checks the caller owns **both**, rather than trusting
the comparison's own row. A comparison should not outlive access to the trees it was computed from.

### 22.3 One endpoint was missed, and an audit caught it

Threading the dependency through seven endpoints by hand missed
`/api/v1/comparisons/{pair_id}/slice` — it kept serving any pair to anyone. Reading the diff did not
show it; enumerating the OpenAPI document and asking which operations lacked the owner parameter
did, immediately.

That check is now a test — `test_every_data_endpoint_declares_an_owner` — so the next endpoint added
without scoping fails the suite rather than shipping. **An authorisation model enforced by
remembering to apply it is not a model.**

### 22.4 What the tests establish

Beyond the unit checks, the same four endpoints are exercised twice over a real store: once as the
owner, expecting 200, and once as a stranger, expecting 404. Parametrised, so adding an endpoint to
the list covers both directions.

The fixture builds its own store with trees **and** isolates rather than reusing the session-scoped
one, because adding isolate data there would change what unrelated tests see.

---

## 23. Receiving a bundle: 202, streamed, whole or not at all

§21 settled *what* an upload is — two trees and their typing data in one request, because a
comparison is the unit the user is asking for. This section is what implementing it decided.

### 23.1 The request receives; it does not compute

`POST /api/v1/comparisons` does three things: take the bytes, check they are plausible, write a
`pending` row. It returns **202 Accepted**, which is the status code that means exactly that.

It cannot do more. Ingesting a 500k-node tree and building its correspondence is seconds to minutes
(§15) — 38 s for the largest pair measured, after threading. That is not work to do while a
connection is held open and a proxy's read timeout runs down. The alternative, ingesting
synchronously because *parsing alone* is fast (5–8 ms), was rejected: it would make the request
duration depend on the input size, so the endpoint would work in testing and time out in use.

What makes 202 safe is a property that already existed: **`dataset_for` serves only `ready` rows.**
An uploaded tree is `pending` until a job has actually written its store, so there is no window in
which a half-built store can be read as though it were finished. This is asserted rather than
assumed — `test_an_uploaded_tree_is_not_servable_until_a_job_has_run` checks that the tree, its
slice and its comparison all 404 immediately after a successful upload.

### 23.2 Streaming, and what it was measured against

Files are copied to disk in 1 MB chunks and the size limit is enforced **during** the copy, so an
oversized upload is refused before it has been written in full rather than after.

The endpoint is deliberately `def`, not `async def`. Reading an upload is blocking file I/O, and
FastAPI runs a sync endpoint on a threadpool; in an `async def` the same reads would stall the event
loop for every other request in the process. With 75 MB bundles that is not a subtlety.

Measured, because "it streams" is the kind of claim that is easy to assert and easy to get wrong —
six concurrent uploads of a 44 MB bundle (two 18 MB trees and an 8 MB table), throttled so they
overlap:

| | |
|---|---|
| baseline RSS | 27 MB |
| peak RSS, six uploads in flight | **27 MB** |
| request body concurrently in transit | 264 MB |
| all six accepted | 202, 4.5 s each, 265 MB written |

Memory did not move. Buffering would have shown ~264 MB.

### 23.3 Validation is cheap at the door and thorough in the job

The endpoint checks that a tree file is non-empty and begins `(` and ends `;`, and that a table has
a tab-separated header — reading 4 KB from each end rather than the whole file. That catches the
common mistake (the wrong file) immediately, with an error naming the field at fault.

It does **not** parse. Full parsing belongs to the job, where a failure becomes a recorded `failed`
status with a reason. Parsing in the request would put a 25 MB parse in the path of a response and
still not remove the need for the job to handle failure — so it would buy a slightly better error
message at the cost of the thing 23.1 is for.

### 23.4 A bundle is whole or it is absent

Three separate places, because the upload has three ways to half-succeed:

* **On disk** — any refusal removes the whole bundle directory, so a rejected upload leaves no
  fragments for a later job to find and mistake for work.
* **In the database** — the two datasets and the comparison are written in one transaction. A
  comparison referring to a dataset that is not there is not a state anything knows how to read, and
  the foreign keys would refuse it anyway.
* **Between the two** — if the database write fails after the bytes have landed, the bytes are
  removed. An orphaned bundle is unreachable by any owner and unclaimable by any job.

A `bundle.json` manifest is written last, and atomically. So a directory with a manifest is a
complete bundle and one without is debris from an interrupted upload — which is what makes orphan
cleanup possible without consulting the database.

### 23.5 The comparison id is the pair id

`Comparison.id` is `{left_id}__{right_id}`, which is the pair id the comparison endpoints already
use. One identifier addresses a comparison everywhere rather than an upload id that must be
translated into a pair id, which is a mapping to keep and a place for the two to disagree.

Dataset ids are generated, not derived from filenames: two users uploading `tree.nwk` must not
collide, and a name is not an identity. Asserted both ways — two uploads of the same bytes by one
owner are two comparisons, and two owners uploading the same filename do not collide.

`display_name` sits on the comparison row rather than being read through a relationship from either
dataset. The user names the comparison, not the trees; and reaching through a relationship to answer
a status poll is a second query and a lazy load on a detached row — which is precisely the bug that
first appeared here.

### 23.6 Status is polled at one endpoint, and answers for failure

`GET /api/v1/comparisons/{id}/status` answers in every state, including `failed`. A client that can
only observe success has to distinguish "still working" from "never going to work" by waiting. It
carries a `ready` boolean as well as the status string, so a client polls a boolean rather than
matching strings it would have to keep in step with this enum.

It is one endpoint for the bundle rather than one per dataset: a comparison is what was asked for,
and either it is ready or the thing the user wanted is not.

### 23.7 Still open

**Nothing runs the jobs yet.** The rows are written and stay `pending`; the queue is the next piece,
and until it exists an upload is recorded but never processed.

**The size limit is a guess.** 128 MB per file, overridable by `PHYLODELTA_MAX_UPLOAD_BYTES`, set
against a 25 MB tree and a 12 MB table. It is a stop on a mistake filling the disk, not a quota —
quotas and retention are still deferred (§19.6) because they need a deployment to be sized against.

**Isolate datasets get no row at upload.** The species is not known until the tree is parsed, and
the isolate store is registered under `isolates-{species}`; the manifest records which raw file
plays which role until the job can name it properly.

## 24. The queue: a row, a conditional UPDATE, and a lease

§23 left uploads inert — rows written, nothing computing. This is the other half.

### 24.1 The database is the queue

No Redis, no Celery, no RQ. §18 settled that a module owns its storage and that the whole backend
still runs from `uv sync` and a directory; a broker is a second service to install, configure and
keep alive, bought for a workload of a few jobs a minute. The database already holds the row,
already has a transaction, and the same code runs unchanged on SQLite and PostgreSQL — which is the
substitution §18 promised rather than one that only works on the engine we happened to pick.

The comparison row **is** the queue entry. A separate `jobs` table was considered and rejected:
there is exactly one job per comparison with the same lifetime, so a second table buys a join and a
way for the two to disagree about status.

It polls rather than listens. `LISTEN/NOTIFY` would be faster and would only work on PostgreSQL.

### 24.2 Claiming is an UPDATE, not a SELECT

The tempting version reads the oldest pending row and then marks it running. Between those two
statements another worker reads the same row, and both compute the same comparison into the same
directory. Instead:

    UPDATE comparisons SET status='running', ... WHERE id=? AND status='pending'

The database decides. Exactly one worker sees `rowcount == 1`. This needs no `SELECT FOR UPDATE`,
which SQLite does not have — so one implementation is correct on both engines instead of correct on
one and approximated on the other.

Measured rather than argued: **eight worker processes racing for 200 jobs produced 200 claims, 200
distinct, zero duplicates.** Work distributed unevenly (1 to 45 jobs per worker), which is what
pull-based claiming is supposed to do.

### 24.3 A lease, because workers die

A worker killed mid-job — OOM, a container restart — leaves its comparison `running` with a
heartbeat that stops advancing. Without recovery that row is unreachable by every worker forever,
and the user polls a status that never moves.

So a running job refreshes `heartbeat_at` every 30 s from a background thread, and any worker
returns jobs whose heartbeat is older than the 300 s lease. The heartbeat is on a thread because the
work is one long blocking call: correspondence on a 500k-node pair is tens of seconds with the GIL
released, and a lease refreshed only between steps would expire inside the longest step — the one
most likely to be running when a worker dies.

The lease is deliberately much longer than the heartbeat interval. Too short and a slow but healthy
job is stolen and run twice; too long and a dead worker's job waits. The costs are not symmetric —
waiting is a delay, stealing is duplicated work against the same directory — so the margin is wide.

`heartbeat` is scoped to the holder. A worker whose job was reclaimed while it was busy cannot take
it back from whoever owns it now.

**Retries are bounded** (3). A comparison that reliably kills its worker is a property of the job,
not bad luck; past the limit it fails with that stated, rather than cycling forever and blocking the
queue behind it.

### 24.4 The worker runs the same pipeline as the CLI

`ingest_tree_file` and `compute_pair` were **extracted** from the catalogue sweep, not reimplemented.
An uploaded tree and a catalogue tree are the same kind of thing and must be canonicalised, stored
and compared identically. A second ingestion path would be the same code with its own bugs, and the
places they would hide — unary-root suppression, projection back onto stored indices — are exactly
the ones that took longest to get right the first time.

The evidence that it is genuinely the same path: an uploaded vibrio pair scores **RF 6,825** with
**1 leaf dropped to reconcile**, which is the number and the quirk the pipeline has been verified
against throughout.

One deliberate divergence: no shared leaf labels raises `NotComparable`. The CLI sweeps every
combination and most are not meant to be compared, so it skips; a worker computing a pair a user
explicitly uploaded fails the job with the reason. Same condition, different meaning, so it is
raised rather than returned — neither caller can forget it.

Failure is a recorded status. Everything runs inside one `try`; anything raised becomes `failed`
with the reason on the row. A worker that dies instead of recording is handled by the lease above.

### 24.5 Uploaded typing data is keyed by dataset id, not species

The catalogue registers isolate stores under a species name because there is exactly one of each. An
uploaded table belongs to one uploaded tree, and two users may both upload salmonella. The dataset
id is already unique and already owned, so it is the key. The `{species}` path parameter is really
an isolate-set id; for catalogue data that id happens to be a species.

### 24.6 Species is declared, or it is unknown — never assumed

An uploaded tree has no filename convention to read a species from, so the upload takes optional
`left_species` / `right_species`.

When either is absent, `same_species` is **null**, not `true`. This matters more than it looks: the
cross-species caution exists precisely because sequence types are numbered per species, so identical
labels across species match no actual organism. Reporting two undeclared trees as "same species"
would manufacture a reassurance nobody gave. Undeclared pairs get their own caution saying the check
could not be made.

Widening that field caught a real bug: `ComparisonSummary.same_species` was still `bool` and returned
500 on the first undeclared pair.

### 24.7 The pair listing now reads the database

`/api/v1/datasets` used to enumerate every combination of an owner's trees and offer each as an
available pair. That was right while the catalogue was the only source — every combination really
had been computed — and became wrong the moment a comparison was something a user creates:

* it emitted `sorted(left, right)` as the id, while an uploaded pair is stored in upload order, so
  **a client following the listed id got a 404**;
* it advertised comparisons nobody had asked for and nothing had computed;
* it was quadratic in the owner's trees and loaded every tree's full label set per request.

Now a pair is listed because a row says it exists, and the evidence — shared leaves, the caution — is
read back from what the computation recorded rather than re-derived, so the listing cannot disagree
with the result it points at. The sweep records rows too, so "a comparison exists" means one thing
whichever route produced it.

What this gives up: there is no longer a way to see that two owned trees *could* be compared. That
is honest, because there is no endpoint to request such a comparison — uploads arrive as a pair.
Comparing two already-owned datasets is recorded under *Deferred by decision*.

### 24.8 Schema changes over a populated database

`create_schema` was `create_all`, which creates missing tables and silently skips any table that
exists, whatever shape it is in. §18 noted this would need to become a migration "once uploads
exist". They now do, and the symptom arrived on cue: `no such column: comparisons.display_name`
against a database holding somebody's uploaded trees.

It now adds missing **columns** as well as missing tables, taking the value for existing rows from
the model's own default so a migrated row and a freshly inserted one agree. Additive only: a
renamed, retyped or dropped column is refused loudly, because guessing means silent data loss. That
refusal is the marker for adopting Alembic rather than growing this function into it.

### 24.9 Still open

**Nothing cleans up.** A finished bundle's raw upload stays on disk, and a failed one keeps its
trees. Retention is still deferred (§19.6) and now has a concrete first job: delete the upload
directory once a comparison is `ready`.

**Only `rf` runs.** The worker computes `DEFAULT_METRICS`; which metrics an uploaded pair should get
— and whether the uploader chooses — is not decided.

**Progress is binary.** A comparison is pending, running or ready; there is no percentage. For a
500k-node pair that is minutes of "running" with nothing to show.

## 25. Authentication: one interceptor, in front of everything

§20 put identity behind a single dependency so the undecided question — whose tokens? — could be
answered later. This answers it, and changes the shape: identity is now resolved by **middleware,
before routing**, and `token` mode is no longer a 501.

### 25.1 Middleware, not a dependency on each route

The previous design put `Depends(current_owner)` on every endpoint. It worked, and it had one
structural flaw: it is a check you must remember to add.

**That is not hypothetical here.** Threading ownership through seven routes by hand, one was missed
— the comparison slice — and it was found by enumerating the OpenAPI document, not by reading the
diff (§22.3). The design had already failed once in exactly the way this replaces.

Middleware inverts the default. Authentication happens before a route is resolved, so a new
endpoint is protected by existing. Making one public requires naming it in `PUBLIC_PATHS`, which is
a visible list somebody can review, rather than an absence nobody can see.

The test changed with it, and got stronger. The old one inspected the OpenAPI document for an owner
parameter on every operation — a *proxy* for the property, checking that each route remembered to
ask. The new one calls every route the application declares, with no credentials, and requires a
refusal. It tests the property itself, and covers a new endpoint the moment it exists.

**Route handlers contain no authentication logic.** They ask for `owner: str = Depends(current_owner)`
and get an opaque id; `current_owner` now does nothing but read what the middleware already
resolved. It kept its name and its signature, which is why adding all of this touched **no route
handler at all**.

### 25.2 Three interceptors, one seam

An interceptor answers one question — who is this request for? — and returns a `Principal`. Nothing
downstream can tell which one ran.

`mock`
: A hardcoded user, nothing verified. The demo runs with no identity provider and no configuration.

`header`
: Owner id from a trusted header. Not authentication either, but the mock has exactly one user and
some properties only appear with two — that a dataset is invisible to a non-owner cannot be shown
with a single identity.

`jwt`
: The real one. Verifies a signed bearer token, RS256 against a provider's JWKS or HS256 against a
shared secret.

**Integrating with PHYLOViZ is writing a fourth and selecting it.** No route, no service, no model
changes. A test asserts that directly: two different interceptors, the same endpoint, identical
response shape, only the identity differing.

### 25.3 The mock is opt-in and loud

A mock that verifies nothing is the most dangerous component here, because it works perfectly. Three
things keep it visible:

* it is **never chosen implicitly** — an unrecognised `PHYLODELTA_AUTH` is a startup failure, not a
  fallback to mock;
* the service **logs a warning at startup** naming the user every request will become;
* the principal carries `mock: true`, surfaced at `GET /api/v1/me`, so a client can say "demo mode"
  rather than presenting a hardcoded user as signed in.

The mock's subject is `local` — the same owner the offline pipeline attributes what it builds to, so
a catalogue from `build-all` is readable in the demo and no existing row was orphaned.

### 25.4 What the JWT interceptor refuses, and why each one matters

A JWT check that passes everything looks identical to one that works. Each of these is tested:

**Algorithms are pinned by configuration, never read from the token.** The classic attack: an RS256
deployment publishes its public key, an attacker re-signs a token as HS256 using that public key as
the HMAC secret, and a verifier trusting the token's own `alg` accepts the forgery. `alg: none` is
refused for the same reason. Proving this needed the forged token assembled by hand — PyJWT refuses
to *encode* it, which is good defence but would have meant the test never reached our verifier.

**The issuer is configured, never discovered.** Keys are fetched only from the JWKS URL this server
was given. Following an issuer named inside an unverified token would let the token nominate who
vouches for it, and would turn this into a request-forgery primitive.

**`aud` is required.** A signature proves who minted a token, not who it was minted for. Without an
audience check, any token from the same provider — issued to any other service — would be accepted
here.

**`exp`, `iss` and `sub` are required**, with 30 s of leeway for clock skew.

**Refusals do not say which check failed.** One message for every way a token can be unacceptable,
so a forger does not learn which thing to fix next.

**A short HMAC secret is refused at startup** (RFC 7518 §3.2, 32 bytes). Refused rather than warned:
a warning in a log is not something anybody reads before going live.

Configuration is validated **when the process starts**, not on the first request that needed it to
work. An incomplete JWT setup cannot serve traffic in an undefined auth state.

### 25.5 Owner ids are namespaced by issuer

`Principal.owner_id` is `{issuer}:{subject}`, not `subject`. Two providers can both mint
`sub: "12345"`; without namespacing, adding a second identity provider would silently merge two
people and one would inherit the other's datasets. Unnamespaced when no issuer is configured, which
is what keeps the existing `local` ownership readable rather than orphaning every row on upgrade.

### 25.6 Fail closed

An interceptor that raises an unexpected exception produces a 503, not a request. Failing open would
be the worst available outcome: every route would run, and `current_owner` would be the only thing
between a stranger and somebody's data.

`/health` stays public so an orchestrator can check liveness without credentials; it reports that
the service is up and how deep the queue is, and nothing about anyone's data. `/metrics` — the
metric *plugin* catalogue, not Prometheus — stopped being public. Nothing needs it before signing
in, and "authenticated unless there is a reason" is the default that stays safe as endpoints are
added.

CORS was revisited, as §19's comment required once auth existed. Origins are now configurable and
still default to `*`, which is **not** the hazard it would be with cookies: credentials are bearer
tokens, which a browser never attaches by itself, so a hostile page can reach this API but has
nothing to send. CORS is not what protects the data here — the token is. `allow_credentials` stays
false deliberately; turning it on would mean cookie auth and the CSRF that comes with it.

### 25.7 What this is not

**This is a resource server, not an OAuth provider.** It *validates* tokens an OAuth provider
issued; it does not run the authorization-code flow, hold client secrets, redirect anybody, or
refresh anything. That half belongs to the frontend or to PHYLOViZ. The distinction matters for
planning: "supports Google sign-in" is this plus a frontend that obtains the token.

**Nothing is authorised by scope.** `Principal.scopes` is parsed and carried but no route consults
it. Authorisation here is ownership — `owner_id` on the row — and that is checked in the database.
Scopes would be a second, weaker mechanism for the same question.

**There is no user table, and no revocation.** A token is valid until it expires; there is no
session to end. Short token lifetimes are the mitigation, which is the provider's setting rather
than ours.

## 26. Retention: discard on success, delete on request, no clock

§23 and §24 both ended with the same gap — nothing ever removed anything. Settled with the user
(2026-09-23), now that the deployment is known: **a university VM with a container volume.**

### 26.1 What was actually accumulating

Measured on one real vibrio comparison (17,645 leaves per tree), end to end:

| | |
|---|---|
| `uploads/` — the raw files posted | **9.7 MB** |
| `trees/` — the ingested columnar stores | 1.7 MB |
| `isolates/` | 1.5 MB |
| `pairs/` — correspondence + RF | 640 KB |
| database | 44 KB |
| **total** | **14 MB** |

**69% of a stored comparison was the raw upload**, and it is redundant: the store can regenerate
Newick (`newick_writer.to_newick`, which `materialise` already uses to feed TreeDiff). Keeping it
buys byte-exact provenance of the submission, not the ability to recompute — adding the triplet
metric later needs the *store*, not the original file.

So a successful job discards its bundle. A **failed** job keeps it, because there the original file
is the evidence of what went wrong.

Measured after the change: 14 MB → **4.0 MB** on success, and 272 KB after deletion — which is the
SQLite file and its WAL, with every data directory empty and no rows left.

### 26.2 No expiry clock, and no quota

The user's call, and the right one for this deployment. A comparison lives until somebody deletes
it.

An automatic sweep trades one failure mode for another, and on a single research VM the trade is
bad: unbounded growth is a disk that needs attention, which is visible and recoverable; a timer is a
result vanishing from under the work that was about to cite it, which is neither. Quotas are
recorded under *Deferred by decision* — the user does not need them for the thesis, and sizing one
needs usage that does not exist yet.

That makes `DELETE /api/v1/comparisons/{id}` **the only way data leaves**, which is why it removes
the derived stores and not merely the rows. Deleting the row alone would leave the expensive half on
disk — the exact problem this section exists to fix.

### 26.3 Deletion is owner-scoped, ordered, and does not free shared data

**Same 404 for "not yours" as for "no such id"**, so deleting cannot be used to probe for existence
any more than reading can (§22.1).

**The comparison row goes first**, because the dataset rows carry foreign keys to it; then the
datasets nothing else refers to; then the files. A crash between those steps leaves files with no
rows, which is inert. The opposite order would leave rows pointing at data that is gone, which is
not.

**A tree another comparison still uses is kept.** Today nothing shares a tree — every upload mints
fresh ids — so the check always frees both. It is written as a real reference check anyway, because
the moment comparing two already-owned datasets lands (also deferred), the naive version would
delete the other comparison's data.

### 26.4 Delete wins over a running job

A comparison can be deleted while a worker is computing it; on a 500k-node pair that window is
minutes. Refusing the delete was the simpler option and was rejected — it strands the user behind
their own long job.

Instead the worker re-checks the row after computing and before recording success. If it has gone,
it discards what it built and moves on. Anything else would finish into a comparison nobody can
reach, leaving its stores on disk with nothing referring to them: exactly the orphan this section
is about, created by the code meant to prevent it.

## Findings carried forward

Observations made during milestone 1 that constrain later work.

| Finding | Consequence |
|---|---|
| The vibrio NJ tree is missing **ST 211**; its leaf set is a strict subset of the UPGMA tree's (17,645 vs 17,646). | RF is defined only over a shared leaf set. Milestone 2 must reconcile explicitly — restrict to the intersection — and record which leaves were dropped, rather than let an implementation quietly assume the sets match. |
| Trees are extremely unbalanced (depth 443 and 604 against ~15 balanced). | Fixed-depth chunking cannot work; summarisation must be budget-driven. Measured separately: a depth-4 chunk yields **7–9 nodes** on these trees, not the ~500 a depth-based cache design had assumed. |
| Isolate TSVs are **8.8 MB** (vibrio) and **12 MB** (clostridium) against **1.3 MB** for both vibrio trees — roughly **7×**. | Metadata, not topology, is the dominant payload. It must be served filtered and per-visible-leaf, never shipped whole (milestone 5). |
| Marginal per-key counts cannot answer an AND query. | The isolate store holds **joint tuples**, not per-key histograms. 254 Bangladeshi isolates and 30 human-source isolates says nothing about how many are both. |

---

## Next: the native core

Directed by the user, 2026-09-20, at the close of milestone 6. Three requirements, which are one
piece of work:

1. **Metrics are not to be written in Python** — they belong in a faster language.
2. **The Newick parser likewise.**
3. **Tree preparation must follow the paper's approach** (Branco, Vaz & Francisco 2024, §1.10).

These converge on one native core rather than three efforts — but **not** by wrapping `TreeDiff`.
An initial claim that "TreeDiff already is a C++ Newick parser, a succinct representation and an RF
implementation, so one core satisfies all three" was **too generous and is withdrawn**. What a
source study actually found:

| requirement | what TreeDiff provides |
|---|---|
| Newick parser | **Rewrite, not wrap.** It takes a `FILE*`, **discards every label** after parsing (`strings.clear()`), and the second tree's parse depends on state left by the first — it is structurally a two-tree routine. Its `add_bit` also resizes the bit vector once per parenthesis, making construction **O(n²)**. |
| succinct representation | **The genuinely reusable asset** — as an idea. `bp_support_sada_extended.hpp` is a renamed copy of sdsl's `bp_support_sada` plus ~10 added operations (`rank10`, `select0`, `first_child`, `next_sibling`, `isleaf`, `post_order_select`, `lca`, `cluster_size`, `num_leaves`, `parent2`). These replace this project's binary-lifting LCA and reverse-pass aggregation with succinct queries. |
| RF distance | Maps 1:1 to the Python implementation — the same `count == container_size` test — and `rf_day.cpp` is an independent Day's-algorithm cross-check, mirroring `_shared_by_day`. A good **oracle**. |
| similarity gradient, `corresponds`, BCN | **Absent entirely.** It does not even retain the LCA for non-matching clades, so not even the `|A|/|B|` lower bound survives. All of §3.3 is net-new C++. |
| a succinct **store** | **Absent.** No serialisation anywhere: the representation is rebuilt from Newick on every invocation. Persisting it is entirely this project's work. |

**Licensing is the binding constraint, and it has a clean resolution.** `TreeDiff` is **GPL-3.0**, as
is the `simongog/sdsl-lite` it vendors; this repository is **MIT**. Linking GPLv3 into an MIT project
does not stay MIT — the combined work becomes GPLv3, with source-disclosure obligations on
distribution. That matters more for an eventual PHYLOViZ merge than for a thesis.

**Decision: build against `xxsds/sdsl-lite` (v3), which is BSD-3-Clause and actively maintained**
(last release July 2026, against the GPLv3 original that needed three patches to build here, §2.2).
Verified to contain every primitive the extended header uses: `bp_support_sada.hpp`,
`rank_support_v5`, `select_support_mcl`, `rmq_support`. The ~10 added operations are reimplemented
here against stock v3 support rather than vendoring the GPLv3 header; they are thin wrappers over
primitives, and the study above records exactly what each one computes.

`TreeDiff` remains in use as an **external-process conformance oracle**, which creates no combined
work and therefore no licensing obligation. That is already how `native/build_treediff.sh` uses it.

**Two hazards found in it, recorded because they bear on trusting the oracle.** A label present in
tree 2 but not tree 1 is default-inserted as `0` by an `unordered_map` lookup and silently maps to
the root — so a mismatched leaf set may give a wrong answer rather than the abort seen in §2.4.
And the parser does not skip whitespace, so a pretty-printed Newick is parsed **wrongly and
silently**; the datasets here are single-line, which is luck rather than design.

**Expected shape of the work**, in the order that keeps a working system at every step:

* a pybind11 module over **BSD sdsl-lite v3**, with the ~10 tree operations reimplemented from the
  primitives rather than vendored
* a **new** Newick parser in C++: string input, labels and branch lengths retained, one tree at a
  time, amortised bit-vector growth (not the O(n²) append), whitespace handled
* **serialisation** of the succinct representation, which has no precedent to copy — the store
  behind `TreeReader`, with the columnar store retained as the reference implementation
* the **correspondence layer** — Jaccard gradient and best-corresponding-node — in C++, in-process
  (§9.1, §9.2). This is net-new code, it is 12.6 s of the 13 s a pair currently takes, and it is
  shared by every metric, so it is written once and belongs on the native side of the boundary
* **contract change first**: split `MetricResult` so correspondence is separate from a metric's
  scalars (§9.1). Doing this before the first C++ metric is written is the point — afterwards the
  coupling is baked into a binary
* RF in C++ as a **subprocess** metric, checked against the Python implementation's 6,825; the
  Python one stays registered as oracle and fallback
* **Triplet** as the second metric (§9.4) — `trip_sht` already runs on the real pair in 2.3 s, so it
  is mostly a matter of wiring it to the subprocess contract
* measured throughout: space (§2.1 predicts ~4x like-for-like) and time, as a thesis result in its
  own right, replicating the paper's reported trade-off on a dataset it did not use

**Open risk**, worth retiring early: that sdsl-lite v3 builds and binds cleanly here. The GPLv3
original needed three patches and is unmaintained (§2.2); v3 is the reason to expect better, not a
guarantee of it. This is the first thing to test, before any porting.

---

## Deferred by decision

Designed for, not built. Recorded so the reasoning survives and so the absence is not read as an
oversight.

**A ranked-list endpoint for divergent clades** — `GET /api/comparisons/{pair}/divergent`, returning
the most-changed clades with their node ids, sizes and similarity. Held pending the frontend's
interaction model (user, 2026-09-20).

The gap it would close is real and measured. `order=difference` (§6) *guides a descent*; it does not
enumerate. Recall of the 50 most-diverged substantial clades is 14% at a budget of 100 — seven times
`order=size`, but still missing most of them. That is structural rather than a tuning problem: these
trees are 443 levels deep, so reaching a specific clade costs budget on its entire ancestor chain,
and a greedy descent follows one path at a time.

Ordering supports **browsing**; a ranked list supports **jumping** — the client shows the list, and
clicking an entry issues `slice(root=<id>)` directly, paying nothing for the path. The two are
complementary, and the list is the one that actually answers "where do these trees disagree". It is
cheap to add: the similarity column is already stored, so it is an `argsort` plus a size filter.

**Measuring Phylo.io's BCN approximation against this project's exact one** — quantifying how often
MinHash/LSH retrieval of ten candidates misses the true best corresponding node, and by how much.
The exact search here is ground truth for it. Method, and three ways to get it wrong, are recorded
under *References and provenance → What is adopted from Phylo.io*. Waits on the new frontend, like
all comparison work.

**A comment-density pass over the whole codebase, once the project is done** (user, 2026-09-23).

The comments are currently written for someone building the thing — they carry the reasoning, the
rejected alternative and the measurement that settled it, because that is what this stage of the
work needed and because much of it fed this document. That density is a working artefact, not a
house style, and it should not be what a reader inherits.

The pass is deferred rather than done now for one reason: the reasoning is still live. A comment
explaining why correspondence is computed for every pair is load-bearing while that is still being
revisited, and becomes noise once it is settled. Stripping it early would mean re-deriving it.

**The criterion, so the pass is mechanical.** Keep a comment when it says something the code cannot:

* a **non-obvious constraint** — 1-based versus 0-based indexing against TreeDiff, `find_close(i) + 1`
  for `num_leaves`, why an inclusive bound is required where a strict one looks natural
* a **measured number** that justifies a choice — 41 KB positional against 236 KB keyed, 27 MB RSS
  under 264 MB of upload
* a **security or correctness property** that is invisible locally — why "not yours" and "does not
  exist" return the same 404, why ownership is checked before the store is opened
* a **pointer to the record** — a `§n` reference, so the long form is findable without being inlined

Remove a comment when it restates the code, narrates the obvious sequence of a function, explains a
decision this document already holds in full, or is addressed to whoever is writing it rather than
whoever is reading it. Module docstrings should survive as orientation; the running commentary
inside functions is where most of the cut is.

The `§n` references make this safe: the reasoning has somewhere to live that is not the source file,
so cutting a comment loses nothing. That is what this document is for, and the pass is partly a test
of whether it has been doing its job.

**Comparing two datasets the user already owns** — `POST /api/v1/comparisons` takes a bundle of
files; there is no way to say "compare these two ids". A user who uploads pair A and pair B cannot
compare A's left tree against B's. §24.7 removed the listing that implied otherwise, since it
advertised pairs nobody could request. The pieces are all there — `compute_pair` takes two stored
ids — so this is an endpoint and a queue entry, not new machinery.

**Quotas and disk limits** — nothing bounds how much one owner may store. Deliberate (user,
2026-09-23): not needed for the thesis, and sizing a quota needs usage that does not exist yet. The
pieces it would attach to are in place — `datasets_for` gives an owner's holdings, and
`retention.remove_comparison` reports bytes freed, so a running total is a query rather than new
bookkeeping.

**Other deferrals** carried from earlier sections: the succinct representation (§2.1, after
correctness); the subprocess metric kind (§3.5, contract defined, not wired); a crosswalk between
label spaces for trees typed under different schemes (§1.7, `label_match` field reserved);
scoped/dynamic per-subtree metrics; and the `trueLeafCount` change in the rendering library, whose
wire half arrived in §4.3.

---

## 27. `GET /trees/{id}/ancestor`: the one thing a panel cannot work out

Added (2026-09-24) after "find this leaf in the other tree" put a single dot on screen.

### 27.1 Why a client cannot answer it

A leaf's cross-tree match is **exact** — leaves correspond by label, so it is the same sequence type
— and therefore the match is itself a leaf. A panel rooted at a leaf shows one dot and no context,
which is the opposite of what the action is for.

Widening has to happen on the receiving side, and that side cannot do it. Each panel holds its tree
only as **the slice it asked for** (§4). A node arriving from the other panel is by construction
outside that slice, so its size, its parent and its ancestors are all unknown locally. This is not
an oversight in the client; it is the direct consequence of never shipping whole trees, and it is
the first place that trade-off has cost something.

An earlier client-side attempt asked correspondence about the leaf's **parent clade** instead,
hoping a clade would be large enough. It was wrong twice. A clade corresponds by best overlap,
which is an approximation, so it traded an exact answer for a guess; and it resolved to a tip
anyway, because Jaccard gives a two-leaf cherry `{a, b}` an overlap of 0.5 with the bare leaf
`{a}`, which nothing beats where the trees disagree. Measured over 400 sampled leaves of
vibrio-nj vs vibrio-upgma, that rule returned a single leaf **400 times out of 400**.

### 27.2 A ceiling on the climb, tried and withdrawn

Climbing to the first ancestor holding 20 leaves looks sufficient and appears not to be, because
branch lengths do not make topology. On the ladder-shaped clades UPGMA produces, a tip's ancestors
step

```
1 leaf  ->  2 leaves  ->  3,311 leaves
```

so the smallest ancestor meeting a floor of 20 is a tenth of the tree — at which point the slice
budget summarises it and the tip that was asked about **disappears behind a wedge**.

The first answer was a second bound, `max_leaves`, set by the caller to its own leaf budget, on the
reasoning that a subtree which fits is drawn tip for tip. **This was wrong, and it shipped.** It
overrode `min_leaves`, so on exactly the ladders that motivated it the climb stopped at the two-leaf
step. Measured over all 17,645 leaves of vibrio-nj -> vibrio-upgma with a 60-leaf ceiling:

| widened subtree | jumps | |
|---|---|---|
| 2 leaves | 428 | 2.43% |
| 3–5 leaves | 898 | 5.09% |
| 6–19 leaves | 3,433 | 19.46% |
| 20–60 leaves | 11,847 | 67.14% |
| over 60 | 1,039 | 5.89% |

**27% landed below the floor the endpoint exists to guarantee**, and 2.4% on two dots and a line —
which says the leaf exists and nothing about where it sits. The user reported it from the screen
before the sweep did, because the sweep only asserted `leaves > 1`: a test written to the bug it had
just seen rather than to the promise being made.

The ceiling is removed. Keeping the target drawn is `keep`'s job on the slice (§27.4), and `keep`
works at any size, so the climb is free to go as wide as the floor requires. Two mechanisms for one
problem, and the weaker one silently won.

End to end on the pair that showed the original bug (clostridium leaf `2368` -> vibrio): the match
is vibrio leaf `2368`, widened to a 20-leaf clade, drawn as 20 of 20 leaves with **zero wedges**,
with the target leaf among them.

### 27.3 Cost

A handful of integers off the memory-mapped `parent` and `leaf_count` columns — no topology is
built and nothing is sent but four numbers. The response reports `climbed` and `reached_root` so a
caller is told when the climb ran out of tree rather than being handed a number that silently
missed the request.

One bug found by the test rather than by reasoning: the `parent` column is **unsigned**, so the
root's `-1` arrives as `4,294,967,295`. A `parent < 0` guard never fires and the climb walks off
the end of the column. The bound is `0 <= parent < n_nodes`.

### 27.4 `keep`: the widened view must still contain what was asked for

`/ancestor` cannot always stay under its ceiling. When a tip's only parent is
enormous the first step is unbounded (§27.2), and the widened root is then large
enough that the slice budget summarises the target back into a wedge — the jump
answers "roughly here" instead of "there it is". Measured over all 17,645 leaves
of vibrio-nj -> vibrio-upgma: **5.89% widened past the 60-leaf ceiling, 1.42%
past a thousand**, one of them to the whole tree.

So `GET /trees/{id}/slice` takes **`keep`**: one node that must be drawn as
itself. The summariser sorts the child holding it ahead of all others, so the
path down is expanded before the budget is spent elsewhere. Nothing is added to
its allotment — see below.

**A bug this nearly shipped.** The first version also topped the keep-child's
allotment up to 2, on the reasoning that two units are the difference between a
wedge and an expansion. That unit comes out of the one held back for each
sibling still to come, so the loop ran out early, dropped those siblings
entirely rather than folding them into wedges, and **lost their leaves** — 1,127
of 17,646 in the first test that ran. Sorting first is the whole mechanism:
going first means `remaining` is still untouched, which is exactly when
`remaining - siblings_left` is largest. The conservation assertion caught it,
which is the argument for asserting conservation on every slice rather than
trusting the allocator.

`keep` is best-effort and costs one tip per sibling passed on the way down, so a
node deeper than the budget stays behind a wedge — with 60 tips, a 60-deep path
spends them all before arriving. Real jumps climb one level, so this is a limit
rather than a problem, and leaves conserve either way.

### 27.4b A silent fallback hid the whole thing

The jump's error handling was `.catch(() => focus(storedId))` — on any failure, root at the bare
node. That is the single dot the endpoint exists to remove, produced deliberately, with nothing on
screen to say a call had failed.

It went unnoticed because the running dev server had been started **before** `/ancestor` existed and
was not launched with `--reload`. Every jump 404'd. The tests passed, the sweep passed on all three
pairs, and the screen kept showing one dot — the failure mode was indistinguishable from the bug
being fixed, which is exactly what made it invisible.

A wrong view that looks deliberate is worse than an error. The view no longer moves on failure and
the panel says why. `test_support/renderHook` gained an async `act` so the case is actually covered:
widening fails, the path stays empty, an error is set.

### 27.4c Saying which one it is

Landing in the right neighbourhood is only half of "find this leaf in the other tree". Among twenty
tips, one of which is the answer, the panel still has to say which — so the arrival is signalled
three ways, none of which is a legend:

The node **flashes five times** in red — deliberately outside the divergence ramp (blue → cyan →
green → yellow) so it cannot be read as a value on the scale — and is dark between flashes, because
what draws the eye is the change rather than the colour. `flashes` and `flashInterval` are
comparison options, so the count is the caller's decision rather than a constant in the library.

**Nothing is said when it works.** A successful jump is already visible — the panel moved and the
leaf flashed — so a line naming it is noise on a screen that already holds two trees. Only failure
speaks, as a modal (`ui/Notice`), because a jump that does not happen leaves the panel it would have
changed looking perfectly fine: a quiet note beside it reads as decoration rather than as the answer
to what was just clicked. That is also why it is `jumpError` on `SideState` and not `error`, which
describes the slice on screen.

**The signal is consumed; the state is not.** Two earlier versions were wrong here:

1. A permanent marker, painted by a node reducer from `arrivedAt`. It went on claiming the node was
   special for as long as the panel stayed open, when what happened is that the view came here once,
   and it competed with the divergence colouring for the same attention.
2. Flashing whenever `arrivedAt` was set. `arrivedAt` *must* persist — it is the slice's `keep`, so
   the node stays drawn on any later re-slice of the same root — but the signal must not. After a
   second jump the other way **both panels lit up**, the one just navigated to and the one still
   holding the previous arrival, and every window resize replayed it.

So the view records each arrival as spent once flashed, and resets that when the panel navigates
away, so the same leaf arriving again is a new arrival.

**The library's `highlightByKey` had to grow an option.** It centred *and* zoomed to `ratio` 0.7,
which on a freshly fitted twenty-leaf subtree crops the surrounding structure — the exact context
the widening exists to provide. `highlightByKey(key, { center: false })` blinks in place; the panel
was just re-rooted around the node, so it is on screen already.

### 27.4d The third colour, and the leaf that is simply not there

A user asked why some branches were black. They were right to ask, and nothing was wrong with the
drawing: a leaf reconciliation dropped has **no counterpart**, so it has no similarity, and the
comparison operator leaves it exactly as the tree drew it. That rule is deliberate and tested —
absent data must look absent, never a fabricated mid-scale colour. Verified on the pair in question:
all eleven black leaves had `similarity = NaN` and were absent from the other tree; all nine
coloured ones scored 1.000 and were present.

What was wrong is that **the legend ran "identical → diverged" and never mentioned black**, leaving
a picture with three appearances and a key for two. Across species that is most of a panel:
clostridium-upgma against vibrio-nj shares 17,489 of 27,962 leaves, so 10,473 are drawn this way.

So those branches are drawn **red** (`absentColor`), and the gradient legend gains a matching
`absentLabel` row, as does the export's colour key. Red rather than the tree's own black: black is
also what an unstyled branch looks like, so "no data" and "nothing has happened here" read as the
same picture, and the whole point is that these two are different.

The row is shown **whenever the option is set** — in both panels, always, exactly like the gradient
beside it. A first version showed it only when such a branch was in view, which is wrong for the
same reason a disappearing axis would be: a key that comes and goes as you navigate is a key you
cannot learn, and its absence reads as "none here" only to someone who already knows the rule.
(That version also had to detect the condition, which it did by walking the layout rather than by
noticing absences while colouring — a reducer runs only when the renderer asks it to, so a legend
driven by that side effect describes whatever happened to be drawn last. Removing the condition
removed the problem.)

Those branches are drawn at the **same width** as branches that do carry a value. Two different
answers, not two degrees of confidence: a thinner line would read as a weaker version of the same
statement rather than a different kind of one.

Legend and colour-key text is sentence case throughout: **Identical**, **Diverged**, **Not in the
other tree**.

**Red forced the flash to move.** A located node blinked in `#ff0000`, which now means "not in the
other tree" on the same screen — a momentary *look here* sharing a hue with a permanent claim about
a branch. The blink colour became an option (`highlightColor`) and the app sets magenta `#d400ff`,
the one part of the wheel nothing else in the view claims: the ramp runs blue → cyan → green →
yellow and absence is red.

The same finding renamed a legend entry in the export. "diverged — no counterpart in the other tree"
was wrong twice over once black exists, since *that* is what having no counterpart looks like; the
yellow end means "shares few leaves with its best match".

**And the menu now answers instead of greying out.** "Find this leaf in the other tree" stays
clickable for a leaf with no counterpart and reports it: *not in the other tree* is the result of
asking, not a reason the question cannot be put, and a disabled item leaves the reader to work out
which of the two it is. A clade is still refused outright, because there the action is the wrong
tool (§27.1).

### 27.5 The sweep

`tools/validate_navigation.py` drives the real route functions — not a
reimplementation — over a whole pair:

* **Navigation.** Expand every wedge from the root until the tree is exhausted.
  Asserts each slice is rooted where it was asked, that its arrays agree in
  length, that every returned node lies inside the requested interval, that
  leaves conserve, and that the union over the whole walk is **exactly** the
  tree's leaf set: no leaf unreachable, none drawn twice, no internal node drawn
  as a leaf.
* **Every leaf, both directions.** For each leaf: the counterpart is in range,
  its **label matches**, the widened root is a true ancestor of it by interval
  containment, the reported size matches the tree, it holds **at least
  `min_leaves`** unless the climb reached the root, and slicing there actually
  **draws the target as itself**. That floor check replaced a `> 1` that let
  two-leaf landings pass — the assertion has to be the promise, not the last
  bug. Leaves without a counterpart are cross-checked
  against reconciliation's dropped count.

Result over all three pairs — 669 navigation slices covering 63,253 leaves, and
**every leaf of every tree jumped in both directions**:

| pair | jumps checked | mislabelled | under the floor | target not drawn | median landing |
|---|---|---|---|---|---|
| vibrio-nj ↔ vibrio-upgma | 35,290 | 0 | 0 | 0 | 35 / 29 leaves |
| clostridium-upgma ↔ vibrio-upgma | 34,980 | 0 | 0 | 0 | 35 / 51 leaves |
| clostridium-upgma ↔ vibrio-nj | 34,978 | 0 | 0 | 0 | 29 / 51 leaves |

Unmatched leaves equal reconciliation's dropped count exactly in all six
directions (1, 156, 10,472, 10,473 …), so no leaf silently loses its
counterpart.

**One false alarm worth recording**, because it is the same trap as §27.3 and
caught a third time: the sweep initially read `corresponds` straight from the
store and tested `target < 0`. The column is unsigned, so "no counterpart"
(`0xFFFFFFFF`) read as a valid node id. The API already translates it to `null`
and the client already skips nulls, so nothing was wrong with the product — but
an unsigned sentinel has now produced a false negative, a real bug and a broken
test in three separate places. Anything reading these columns directly must
translate first.

---

## 28. The library: what belongs in it, and what does not

Moved here from `code/lib/README.md`, which keeps the module map and the API surface. The *why*
lives in one file; the *what* lives beside the code it describes.

### 28.1 The boundary

`phylo-tree-viewer` is a standalone npm package and is **backend-agnostic**. Nothing under its
`src/` imports anything outside it, which is what makes it publishable and is checked rather than
asserted. The dependency arrow points one way: app → lib.

**Data in, not fetch.** The library takes trees, isolate counts and colours through options and
setters and never makes a request. That is what lets the same package serve `lib_demo`, which reads
static files, and `web`, which reads a slicing API — two consumers whose data sources have nothing
in common.

**Composable operators.** Each interaction is an operator in its own file, talking to the viewer
only through its public surface: events, the node- and edge-reducer pipelines, the collapse hook and
the right-reserve hook. Any subset attaches to any viewer, and two viewers stay independent. This is
what made the comparison view possible without a "comparison mode" inside the viewer.

**Structure-preserving transforms.** Sibling ordering and reflection change the drawing, never the
topology, the parent/child links or the branch lengths. A displayed tree is always a legal
representation of the input.

### 28.2 What the server pushed back into the library

Three things arrived from the frontend and were deliberately pushed down into the library, each for
the same reason: they are statements about *how a comparison is presented*, and the library is what
presents it.

* **`trueLeafCount`** (§4.3). A server-summarised clade has no children to count, so walking it
  reports 1 and every wedge draws at minimum size regardless of whether it hides ten leaves or ten
  thousand. The consumer supplies the real count.
* **Honouring an incoming `collapsed` flag.** `prepareTree` decided collapse with a predicate, so a
  server that had already decided which clades were wedges could not say so and they rendered as
  leaves.
* **The comparison report** (`export/comparison_report.ts`). The frontend built it first. It was
  moved because the panels, the gradient, the wedges and the bars are all drawn here: a report
  assembled elsewhere describes a picture it cannot see. What stayed in the app is the one thing the
  library must not know — the shape of this backend's JSON.

### 28.3 Export: one layout, three files

`renderReport` produces HTML. The PNG and PDF are **rasterised from that same HTML** rather than
laid out again, through an SVG `foreignObject` — the technique `snapshot.ts` already uses for the
panel overlays. Re-implementing the layout per format is how two of the three quietly stop matching
the third.

The PDF is written by hand rather than with a library: a page per slice, each carrying a JPEG,
because a PDF embeds JPEG verbatim (`DCTDecode`) while a PNG would have to be decoded and
re-deflated. That is where a hand-rolled writer would stop being worth it.

Two bugs shipped in the first version of this and were found by opening the file, not by a test:

1. The report's CSS was scoped to `body`, and a `foreignObject`'s root is a plain `div`, so **none
   of it applied** — the PDF came out in the browser's default serif with its text against the left
   edge. The rules are scoped to `.report` now, which the `body` also carries.
2. Height was measured before the embedded images had decoded, so the figures measured zero, the
   document was rasterised taller than the canvas, and the last third was **cut off**. `measure`
   awaits `img.decode()` first.

Both are the same lesson: a rasteriser is only as correct as the layout it measures, and neither
failure is visible from inside the code.

---

## 29. The frontend: a thin seam over a slicing API

`code/web` is React 19 + Vite. It owns navigation and menus; the library owns rendering. The seam is
narrow on purpose.

### 29.1 One `createComparison`, then `setTree`

The two panels are built **once**. Navigation replaces their contents rather than rebuilding them,
because tearing down and re-creating two Sigma renderers on every expansion is expensive and loses
the camera. Providers are read through refs rather than captured, since the library keeps the
functions it was given at construction and a closure over the first slice would serve it forever.

### 29.2 The budget is a property of the viewport

How many leaves to ask for is computed from the panel's measured height at ~14px a leaf, quantised
to 25 so a layout settling from 600px to 577px does not cost a second request. It returns **zero**
before measurement rather than a placeholder, so a panel makes one request instead of two.

This replaced a fixed budget of 400, which in a 700px panel is 1.7px a leaf: the terminals fused
into a solid black bar. Asking the server for more than the client can draw is this project's
central failure in miniature — the request succeeds, the bytes arrive, and the picture is worse.

### 29.3 The URL names what is on screen

Comparison, both navigation paths, and every view option are in the hash. Refreshing a view of two
17,645-leaf trees must come back to it, and a link that does not carry the presentation would show
the recipient a different figure from the one being described. Only non-defaults are written, so old
links still open. `replaceState`, not a hash assignment, or Back would mean "undo one expand".

Keeping the options in `App`'s state while the navigation lived in the URL is exactly how the two
came to disagree — a refresh restored the trees with the colouring reset under them.

### 29.4 Menus answer, they do not grey out

A context menu item is **omitted** when it could never apply where the menu was opened, and **shown
with a reason** when it applies but cannot run. The one deliberate exception is "Find this leaf in
the other tree" for a leaf with no counterpart: *not in the other tree* is the result of asking, not
a reason the question cannot be put, so it stays clickable and reports (§27.4d). A clade is refused
outright, because there the action is the wrong tool — a clade corresponds by best overlap, and
offering to jump presents a guess as a location.

### 29.5 What the panels are told, and what they work out

The frontend never invents a comparison value. `similarity` is carried **on the node** rather than
looked up by id, because a stored id is a pre-order index *within one tree* and the two trees'
ranges overlap — a lookup painted one panel with the other tree's numbers. Divergence is `1 −
similarity`, and feeding the raw similarity to a scale labelled identical → diverged drew every
shared clade at the diverged end.

### 29.6 Robustness, measured rather than assumed

Two tools, deliberately different in kind:

* `code/server/tools/validate_navigation.py` — expands every wedge of a tree until it is exhausted
  and jumps **every leaf in both directions**, checking one invariant exhaustively against the real
  route functions (§27.5).
* `code/server/tools/simulate_usage.py` — walks the API over HTTP the way the frontend does, through
  the middleware, validation and JSON serialisation, and spends most of its effort on what a client
  can get *wrong*: budget and root boundaries, eight refusal cases including path traversal in a
  tree id, a real upload through to ready and sliceable, three bad uploads, delete and
  double-delete, and 36 concurrent slices. **54 checks, 0 failures.**

The happy path is covered by the unit suites; a server is robust to the extent that it says no
clearly, which is what the second tool measures.


---

## 30. The metric is the uploader's choice, and it lives on the row

Asked for (2026-09-24) after the frontend shipped: the upload had no say in which metric was
computed, so every comparison got `rf`.

### 30.1 The pipeline already supported it; nothing exposed it

`build_pair` and `run_comparison` have always taken a list, and §9 had already established why
several are cheap: **the reconciliation and the clade correspondence are done once per pair and
every metric runs against them**, so a second metric costs only its own work rather than another
best-match search. What was missing was a way for the request to say so.

### 30.2 On the comparison row, not on the worker

`run_comparison` took its metrics from a **worker** argument, which the CLI supplied. That is the
wrong place, and quietly so: a worker flag applies to whatever job the worker happens to claim, so
two comparisons uploaded with different choices both get whichever flag the running worker was
started with — and which one you get depends on which process picks you up.

The request is what knows what was asked for, so `Comparison.metrics` holds it (comma-separated,
defaulting to `rf`), and the worker prefers the row over its own default. An explicit argument still
wins, which is what lets a rebuild ask for something specific.

### 30.3 Refuse by name, before reading a byte

An unknown metric is a **422 naming what the server does have**, not a silent fall back to the
default. A typo that fell back would produce a comparison the user did not ask for and cannot tell
apart from one they did — minutes later, in another process.

It is validated before the bundle is read. The names are in the request, so refusing after streaming
seventy-five megabytes to disk would be work spent to reach an answer that was available at once.
Duplicates are dropped rather than computed twice: asking for the same metric twice is a slip.

### 30.4 The client asks what exists

The panel reads `GET /api/v1/metrics` rather than carrying a list. Metrics are plugins (§11), so a
hardcoded list is a second registry that goes stale the moment one is added — and `available` is a
fact about the *deployment*: a metric can be registered and have no runtime. Only available ones are
offered, and the chooser appears only when there is more than one. If the call fails the panel
offers nothing and the upload proceeds on the server's default, which is the honest fallback — not
being able to choose beats choosing something absent.

Manifest descriptions are written for someone implementing against the metric and run to a
paragraph, so the form shows the first sentence and leaves the rest to the endpoint.

### 30.5 What this exposed in the simulation

`tools/simulate_usage.py` checked that an upload "reaches a terminal state". It passed — while the
trees it was sending had a **trifurcating root**, which the ingest refuses (`assert_rooted_binary`).
Failure is terminal too. The check now requires *ready* and reports the error when it is not, and a
non-binary tree is one of the bad-upload cases rather than the accidental content of the good one.

The same weak-assertion mistake as §27.2's `leaves > 1`: an assertion has to encode the promise, not
the last thing that went wrong.


---

## 31. Removing a comparison, from the list

The `DELETE` endpoint has existed since §26; nothing in the frontend reached it, so the only way to
remove anything was curl. Added (2026-09-25) for the demo deployment, where other people will be
uploading.

**A sibling control, not a nested one.** The row is already a button. A remove button *inside* it
would be invalid markup, and the browser's own repair of that puts a destructive action where a
click meant to open the comparison can land. It sits beside the row instead, at 45% opacity until
the row is hovered or it is focused — a list of red buttons competing with the rows would be the
loudest thing on the page, and this is the rarest action on it.

**The confirmation is the same `Notice` the failed jump uses** (§27.4c), given an optional `confirm`
action rather than a second component: a separate confirm dialog is the same markup with one more
button, and two of them drift. Cancel comes first and takes focus, and **both Escape and the
backdrop dismiss** — the fastest way out of the dialog must not be the irreversible one. Both
buttons disable while the request is in flight, since a second click would be a second `DELETE`
against a row the first one has already made a 404.

**What it removes** is stated before it happens: the comparison, both trees, and any typing data
only it was using. Trees another comparison still references are kept — verified on the running
service, where deleting an uploaded pair took its two trees with it and left the three catalogue
pairs and their three trees untouched.

### 31.1 The catalogue pairs are deletable too

There is no marker distinguishing a pair the offline sweep built from one someone uploaded — §19
made that deliberate, so that "a comparison exists" means one thing and the listing does not have to
union the database with a directory scan. The consequence is that the demo's own exhibits can be
removed by anyone using it, and under mock auth (§25) *everyone is the same user*, so one visitor
can delete what another came to see.

Left as it is for now, with the owner informed: restoring them is `phylodelta build-all --if-empty`,
and a guard would be either a `seeded` column or a refusal keyed on id — both of which reintroduce
the two-kinds-of-comparison distinction that §19 removed on purpose. Worth doing only if it actually
happens.


---

## 32. An unrooted NJ tree is resolved at the root, not refused

Found by the user uploading `aureus-rapidnj-tree.nwk` (29,208 leaves) against
`staphylococcus-nj-tree.nwk` (10,659, every one of them also in aureus). The job failed with
`ValueError: 1 internal node(s) are not binary, first at pre-order index 0 with 3 child(ren)`.

**What the file is.** Every node binary except the root, which has three children — the file ends
`...):12.938,'10103':0,'9630':3.4802);`. That is how rapidNJ and most neighbour-joining tools write
an **unrooted** tree: three is the unrooted degree, and the root is only where the file had to begin.
The staphylococcus NJ tree happens to be written binary; the rule cannot depend on which tool wrote it.

**Decision (the user's call, 2026-09-25):** resolve a root of degree exactly three at ingest, after
unary suppression (§1.4). The child on the **longest branch** stays under the root; the other two
are joined under a new node with a zero-length branch. Recorded as `resolved_root` in `meta.json`
and in `GET /trees/{id}`.

**Alternatives considered.**

| | |
|---|---|
| refuse, with a clear message | honest, but every NJ tree in the wild fails, over a convention — the argument §1.4 already accepted for unary roots |
| midpoint rooting | a less arbitrary root, but it re-roots the *whole* tree: every clade can differ from the file, where resolving adds exactly one |
| **resolve on the longest branch** | chosen: one clade added, none lost, and root-to-leaf distances unchanged |

**Why longest and not first.** First would make the stored tree depend on which clade the tool
happened to write first; the test writes the same tree both ways and requires the same clades.
Longest is also the branch that most separates one part of the tree from the rest, the usual choice
when there is no outgroup. NaN lengths count as shorter than any; ties go to file order.

**What it costs, stated rather than hidden.** Rooted RF compares clades, and an unrooted tree has
none until it is rooted, so *any* root the server picks is a choice the source file did not make.
Resolving adds one clade, `{the two joined children}`, which can move RF by one. For aureus that is
one clade in 29,206. The larger point is a finding in its own right: **rooted RF between two NJ
trees measures their rootings as well as their topologies.** An unrooted metric would not, and is
the right one to add if NJ pairs become the main use.

**Still refused, and now by name.** Four or more children at the root, or any multifurcation below
it, is a real polytomy, not a convention: resolving it means choosing among many binary trees.
`assert_rooted_binary` raises `NotRootedBinary`, and the worker reports it as
`The left tree (a.nwk) was not accepted: it is not a binary tree: its root has 4 children …` —
naming the side and the file, not an exception class and a pre-order index the user has never seen.

**Measured.** The aureus tree resolves in 83 ms (58,415 nodes = 2 × 29,208 − 1). The uploaded pair
went through the HTTP API and the worker to *ready* in 0.9 s: RF 10,657, 18,549 aureus leaves
dropped to reconcile to the shared 10,659.


---

## 33. A found leaf stays marked until the user clears it

Reverses the "five flashes, then nothing" of §27.4c, on the first real usage evidence: a supervisor
asked that a leaf found with *Find this leaf in the other tree* either blink for longer or keep a
different colour until a button removes it. In use, the leaf was lost the moment the flashing
stopped, while the eye was still going back and forth between the panels.

**Decision:** flash, then stay. The leaf still flashes five times in magenta — the change is what
draws the eye — and then stays magenta. The panel header names it, **"Found: 6555 ×"**; the × or
Escape clears it. A new jump moves the mark, and there is one mark across both panels, so marks
never pile up.

**Why not blink for longer.** Any fixed duration is wrong for someone: too short for whoever looked
away, too long for whoever has already found the leaf. Blinking that lasts is also what WCAG 2.2.2
asks to be stoppable beyond five seconds — so a longer blink needs a stop control anyway, which is
this design with the distraction left in.

**Correction: "until the user clears it" did not include going back.** Reported from use, after the
mark shipped: jump to a leaf, then widen the view one level, and the leaf re-collapsed behind a
wedge with nothing to show where it had gone. So the one question a mark exists to answer — where
does this leaf sit in the whole tree — was the question it could not survive.

The cause was that `keep` carried two meanings and one lifetime. It is both the slice parameter that
forces a node to stay drawn *and* the mark itself (`arrivedAt`), and `back()` cleared it, on a rule
written for a different case: that carrying a stale `keep` into a navigation would re-expand a
branch the user had moved on from. True of {@link focus} into another clade, which can land
somewhere the node is not. Not true of **back** or **reset**, where the new root is always an
*ancestor* of the old one, so the marked node is still inside the view and pinning it is exactly
what was wanted.

**Decision:** the mark and the pin are one state with one lifetime — set by a jump, moved by the
next, dropped by `focus` into a different clade, and otherwise removed only when the user asks.
Clearing it from the header now also unpins (`clearMark`): leaving `keep` behind held a leaf out of
a wedge for a mark that was no longer on screen or in the header, which is a pin nothing explains.

**`keep` is still best-effort, so the slice now says where the node went.** It holds at any subtree
size but **not at any budget**: it sends the containing branch first, which is free while budget
remains, but a clade still needs an allotment of 2 to be expanded rather than drawn as a wedge, and
down a deep path from a distant root it does not get one. Measured on vibrio-nj from the tree's own
root, `keep` is honoured at a budget of 200 and not at 50 — and 50 is the viewport default. So
backing out to the whole tree still puts the marked leaf behind a wedge.

That cannot be resolved in the client: a wedge's subtree is not in the slice at all, so the browser
has nothing to test containment against. The server does — `_holds` is an interval test the
summariser already performs — so the slice reports it, as `kept: {node, exact}`: the node itself
where it was drawn, the wedge containing it where it was not. `exact` is the flag worth having,
because it is the difference the user has to be told about.

With it the frontend marks the wedge and says so — **"Found inside: 6555 (in this clade)"** rather
than "Found: 6555" — and the mark is placed by rendered node rather than by comparison key, because
a wedge has no key: it is a group, not a thing, so keying by name matches every unnamed internal node
at once. That is what `ComparisonOperator.highlightByNode` is for, and why identity in this app
travels in `metadata.storedId` rather than in a label.

**An out-of-range `keep` is now refused rather than ignored.** A node outside the requested *root*
is legitimate — a client can race a navigation — and comes back as `kept: null`. An id the tree does
not have cannot ever become valid, and swallowing it returned a slice that looked perfectly fine.

**What §27.4c was protecting against still holds** — for a mark the *view* leaves behind unasked,
which would go on claiming a node is special. A mark the user asked for, named on screen and with a
visible way to remove it, is their state rather than the view's claim. That is why the library
default stays temporary (`persistHighlight: false`, so `lib_demo` is unchanged) and the app opts in.

**Two things a lasting mark needed that a flash did not:**

* **Held by key, not by graph id.** Graph ids are minted by layout, and a lasting mark outlives
  re-layouts — a resize, the cladogram/phylogram switch, a re-slice. The operator now keeps the
  node's key and resolves it on every draw.
* **Independent of the colouring.** `setEnabled(false)` cleared the highlight, so switching the
  divergence colouring off would have taken the user's mark with it. A persistent mark survives.

**Escape is claimed by whatever it closes.** The context menu, the View options menu and the
notice all close on Escape; each now calls `preventDefault()`, and the view clears the mark only on
an Escape nobody claimed — closing a menu must not also remove the mark.

Verified in the browser: the mark and chip still there after six seconds; Escape clears both;
Escape with a menu open closes the menu and keeps the mark; a jump in the other direction moves the
mark to the other panel; × clears it.

---

## 34. Measured against Phylo.io

The measurement the whole project exists to support. Taken 2026-09-25/26, and **re-taken after the
first attempt was found to be measuring the wrong thing** (§34.11). Every figure below is now from
the campaign of 2026-11-01/02 on tag `v0.1.0` (§34.20) unless it says otherwise, and §34.21 lists
what moved. Figures inside a passage about an earlier run are that run's.

Full tables: `code/bench/results/TABLES.md`, generated by `harness/make_tables.py` from the raw
JSON. Nothing is transcribed by hand — a copied number stops matching its source the first time
anything is re-run.

### 34.1 Method

A **ladder of ten pairs**, 1,000 to 564,640 leaves, built from the real vibrio pair by
`tools/make_ladder.py`. Three regimes:

* **Below 17,645 — pruning.** Sample N of the 17,645 shared leaf labels (seeded per rung, so it is
  reproducible and not the same subset at every size) and rebuild *both* trees keeping only those.
  A node left with one child by pruning is collapsed into that child: a degree-1 chain is an
  artefact of the pruning, not topology the tree ever had.
* **At 17,645 — the real pair, untouched.**
* **Above 17,645 — nesting relabelled copies.** `grown = (grown, copy_k)`, repeated; 564,640 leaves
  is 32 copies of the original. **Nested, not siblings**: a flat join of N copies under one root
  would halve the effective depth, and the correspondence search's pruning bound depends on shape
  (§15.1), so a flat construction would make the search artificially easy.

Copy *k* carries the **same leaf-label suffix on both sides of the pair**, so copy *k* of the left
tree corresponds to copy *k* of the right. This is load-bearing: a first version used a different
tag per side, which would have made every rung above 17,645 a 50%-shared pair rather than a
comparison of two trees over one taxon set.

**Two construction bugs, both caught by verification rather than by reading the code.** The first
version relabelled by regular expression over the Newick text; because `to_newick` writes
`name:length`, the lookahead matched the **branch length** and left every label untouched, so the
"copies" were exact duplicates and the 35,290 rung held only 17,645 *distinct* leaves. The second
was the differing suffix above. Every rung is therefore checked for leaf counts, shared-set overlap
and depth before it is used. The four pruned rungs are 100% shared and the other six 99.9943%
(§34.20); depth runs 79 to 207 in the NJ trees and 68 to 474 in the UPGMA trees.

Both tools, same pair, same origin, uncompressed, Chrome 156.0.8078.74, viewport 1440x900, one fresh
page each, on a 24 GiB machine with 10 cores — 4 performance, 6 efficiency. PhyloDelta is the **median
of six samples** per rung after a discarded warm-up; phylo.io is the median of three loads at 17,645,
35,290 and 70,580 and a single sample elsewhere, because at the larger rungs one sample costs ten
minutes.

**The backend uses 2 of those 10 cores** (`PHYLODELTA_THREADS=2`), which is the deployment setting
and the one every build figure here reports. It became the deployment setting *late*: this paragraph
claimed it while `docker-compose.yml` still set `0` in all three services, so the deployed system
took every core and the numbers below described a configuration nobody was running (see
Corrections). §34.8 is the measurement behind that choice. The
machine is therefore never worked flat out in these numbers, and the server costs quoted are what a
two-core deployment pays.

This section used to argue that the browser-side measurements need not be re-run when the thread
setting changed, because a store is bit-identical at any thread count. That is still true, and no
longer needed: the campaign of §34.20 measures everything on a 2-thread store from one tag.

Phylo.io is timed in **two phases**, and this is the correction that matters: *paint* (two trees
drawn) and *compare* (its best-corresponding-node worker finished). Only the second is the job
PhyloDelta is doing, because a slice arrives with its similarity values already inside it.

### 34.2 Result

| leaves | phylo.io paint | phylo.io compare | PhyloDelta | advantage |
|---|---|---|---|---|
| 1,000 | 0.3 s | 5 s | 0.21 s | 23x |
| 2,500 | 0.9 s | 18 s | 0.21 s | 88x |
| 5,000 | 1.8 s | 52 s | 0.21 s | 247x |
| 10,000 | 4.1 s | 201 s | 0.21 s | **965x** |
| 17,645 | 8.5 s | **did not finish in 600 s** | 0.21 s | — |
| 35,290 | 23.4 s | **did not finish in 600 s** | 0.21 s | — |
| 70,580 | 74.9 s | **did not finish in 600 s** | 0.22 s | — |
| 141,160 | **crashed** | **crashed** | 0.19 s | — |
| 282,320 | **crashed** | **crashed** | 0.21 s | — |
| **564,640** *(1,129,279 nodes)* | **over 660 s** | **over 660 s** | **0.21 s** | — |

Every rung is measured for both tools. `over 660 s` is that attempt's limit and not a failure of the
tool; `crashed` is its renderer's own failure.

**The claim this supports is narrower than "phylo.io cannot show trees this large", and is true.**
It paints 70,580 leaves in 75 s, in three loads of three. What it does not do is *complete a
comparison*: none finished at 17,645, 35,290 or 70,580 leaves, in 600 s over nine loads or in 30
minutes over three, and in those three the renderer was still alive at the end. That starts at
**17,645 leaves — the real vibrio pair**. The comparison this project was built for is, on real data,
beyond what the incumbent finished in half an hour. Whether it is very slow or never ends cannot be
told from here; 17,645 is also the first rung with an unshared leaf (§34.20), and that was not tested.

Given 30 minutes and a 16 GiB heap cap, 141,160 and 282,320 **crash the renderer process** after 4.5
and 7.5 minutes, peaking at 10,392 and 10,289 MiB, and 564,640 had painted nothing when the 30 minutes
ended, at 10,657 MiB.


**The target scale is met and measured.** At **564,640 leaves / 1,129,279 nodes** — twice the size at
which phylo.io's renderer last crashed — PhyloDelta opens the comparison in a median **0.21 s** on
3.6 MiB, over six samples. Medians run 0.19 to 0.22 s across the ladder, so the curve is flat rather
than merely shallow. Its server build cost 242.4 s at 2 threads, and that is in the table too.

**What that 242.4 s covers**: receiving the bundle, parsing both trees into the columnar store,
reconciling the two leaf sets, the clade-correspondence search, and computing RF — the whole
production path, because it is measured by uploading and polling rather than by calling a function.
It is not broken down further here: §17.1 already profiles those stages against tree size, and
**the correspondence search is essentially all of it** — 207 s of the cost at 282,320 leaves before
parallelisation, against under 2% for everything else combined.

### 34.3 The mechanism, which is not the one expected

**Phylo.io does not render the whole tree either.** Its drawn output stays in one range across the
ladder — 640 to 1,254 SVG paths, 6,506 to 10,166 DOM nodes — never proportional to the tree. The intuitive
story, "they draw everything and we draw a slice", is false, and an examiner reaching for it is
answered by their own counts.

What differs is upstream, and it is not mainly the *tree*: it is the **comparison**. Their own phase
split shows parse and layout are cheap and near-linear, while the comparison is **93-98% of total
time at every size that completes**, growing 3x to 4x per doubling. Their heap grows the same way —
26 -> 95 -> 278 -> 1,127 MiB — because it holds the tree model *plus* MinHash sketches *plus* a
score per node, and the last two scale with the comparison.

That is the same finding as this project's own correspondence search being the quadratic step
(§17.1), reached independently by two implementations. **The difference is not the algorithm's
complexity but where it runs**: theirs in the browser on every load, this one once, offline, on a
server — 2.0 s to 242.4 s of precompute at 2 threads, paid before anyone opens anything.

PhyloDelta is flat at ~0.2 s and **3.6 MiB at every rung** not because it draws less, but
because the slice is sized by the viewport and arrives with its comparison already computed.

### 34.4 Accuracy: what the approximation costs

Phylo.io maximises Jaccard over **ten candidates** retrieved by MinHash/LSH (`worker_bcn.js`); this
project maximises over every node. Ours is therefore an upper bound and every gap is a retrieval
miss. Run on rungs with **identical leaf sets**, so no difference can be blamed on unmatched-leaf
handling.

| leaves | clades | exact match | missed | median gap | worst gap |
|---|---|---|---|---|---|
| 1,000 | 998 | 947 (94.9%) | 51 (5.1%) | 0.138 | 0.700 |
| 2,500 | 2,498 | 2,384 (95.4%) | 114 (4.6%) | 0.167 | 0.764 |
| 5,000 | 4,998 | 4,772 (95.5%) | 226 (4.5%) | 0.167 | 0.584 |
| 10,000 | 9,996 | 9,528 (95.3%) | 468 (4.7%) | 0.125 | 0.781 |

**Each row is one draw, and the draws differ.** The 2,500 rung run five times on one input, same
code, missed 114, 105, 144, 113 and 163 clades, 4.2% to 6.5%, with a worst gap from 0.532 to 0.995,
and only 2,285 to 2,324 of the 2,499 scores matched the first run exactly. The worker's retrieval
draws on `Math.random`, so a range is the honest form of this result and a single percentage is not.

**This is largely favourable to them**: the approximation is right ~95% of the time, and in no case
did it beat the exact search, which is the invariant that validates the method.

But the misses are not small. The worst observed is a clade scored **0.995 below** its true value.
An earlier run found them concentrated in mid-sized clades — under 1% at 2-4 leaves, rising to 20-27%
at 65-1024 — which is exactly the range a user navigates through; that breakdown was not recomputed
in this campaign. And the tool cannot tell which case it is in.

The honest summary is therefore **not** "their method is wrong". It is: *a ten-candidate LSH
retrieval is usually right, is occasionally wrong by most of the scale, and offers no signal
distinguishing the two.* That is a result about their method which they cannot produce themselves,
because producing it requires an exact search to compare against.

### 34.5 Why the backend build is as fast as it is

Asked directly, and worth answering in one place, because the reasons are four decisions taken in
four different milestones and nothing until now connected them. Building a 1,129,279-node pair in
4.0 minutes on two threads is a quadratic search with a very small constant:

* **A native extension** — ~13x faster than the Python reference on this pair (§15). Honestly
  bounded there too: 1.3x on dissimilar trees, where the pruning stops biting.
* **Parallelised** across 10 cores, 5.5x at large sizes (§17.3).
* **An exact pruning bound** (§15.1), which is the largest of the four. Since
  `Jaccard <= min(a, c) / max(a, c)`, once a candidate has scored `best` only clades with size in
  `(a * best, a / best)` can beat it; candidates are visited nearest-size-first and the window
  tightens on every improvement. It prunes what *cannot* win, not what looks unlikely.
* **The interval encoding** (§1.2): a clade's leaves are the contiguous range
  `[i, subtree_end[i])`, so intersections are integer arithmetic rather than set operations.

**A caveat on the synthetic rungs.** Clades in different copies share no leaves, so those
comparisons are the cheapest kind — empty intersection, early exit. The pruning bound is on clade
*size*, not leaf identity, so a 100-leaf clade is still scored against similar-sized clades in all
32 copies and the growth stays cleanly quadratic; the construction does not decompose the problem.
But on a real tree of that size, similar-sized clades would genuinely overlap and each candidate
would cost more. **The synthetic construction may therefore flatter the backend**, by an amount not
measured here.

None of this is the thesis claim — §0 says backend cost explicitly is not — and 4.0 minutes for a
one-time offline job is unremarkable. It is recorded because the question "how is that possible"
is the obvious one to ask, and the answer should not have to be reassembled from four sections.

### 34.6 The request a panel actually makes

The mechanism, measured directly rather than inferred from the browser timings.

| leaves | median | response | leaves drawn |
|---|---|---|---|
| 1,000 | 1.7 ms | 5.4 KiB | 50 |
| 17,645 | 1.6 ms | 6.9 KiB | 50 |
| 141,160 | 1.6 ms | 6.7 KiB | 50 |
| **564,640** | **1.6 ms** | **6.0 KiB** | 50 |

A **565x** increase in leaves moves the median from 1.7 ms to 1.6 ms and the payload from 5.4 KiB to
6.0 KiB. Latency and size are set by the viewport budget, so neither tracks the data. Every other
table in this section reports a consequence of that; this is the cause.

With MAST on the pair the figures are the same: 1.6 to 1.7 ms and 5.3 to 7.0 KiB up to 35,290, the
last rung with MAST under the 16G budget (Table 12).

### 34.7 Thread scaling, and the property that had to be checked

Asked directly (2026-09-26). **Only one step of the build is parallel** — the clade-correspondence
search — so it is driven directly rather than timed through a whole build, which would dilute it
with the single-threaded parse, reconciliation and metric around it. 70,580 leaves, best of three.

| threads | time | speedup | efficiency | identical to 1 thread |
|---|---|---|---|---|
| 1 | 6.70 s | 1.00x | 100% | yes |
| 2 | 3.63 s | 1.84x | 92% | yes |
| 3 | 2.61 s | 2.57x | 86% | yes |
| 4 | 2.04 s | 3.28x | 82% | yes |
| 6 | 1.76 s | 3.81x | 64% | yes |
| 8 | 1.57 s | 4.26x | 53% | yes |
| 10 | **1.44 s** | **4.66x** | 47% | yes |

**The last column is the result; the rest is context.** Each index's answer depends only on
read-only inputs, so it must be bit-identical whatever the thread count. A race in a search like
this would not crash — it would quietly return a slightly wrong best corresponding node, and no
timing number would ever reveal it. Checked element-wise against the single-threaded reference at
every count.

**The knee is at 4 threads, which is the number of performance cores** on this machine (10 cores,
4 performance + 6 efficiency). One to four buys 3.28x at 82% efficiency; four to ten buys only
another 1.42x and drops efficiency to 47%. For a shared machine, **4 threads is the better trade**:
1.4x slower than 10, for 2.5x fewer cores. `PHYLODELTA_THREADS` exists for exactly that choice.

**4.66x falls short of §17.3's 5.5x**, and of the 5.71x this section used to carry from an older run
(13.20 s to 2.31 s). The tables at the tag already read 4.48x, so that figure was stale here rather than
overturned by this campaign. The cause of the difference was not isolated.

Why it is not linear, stated because the gap is the interesting part: only 4 cores are full-speed,
and the search is memory-bandwidth sensitive, so threads contend for cache as well as for cores.
Neither is fixable by scheduling; both were predicted in §17.3 before this was measured.

### 34.8 Build time at pinned thread counts

Table 8's builds used the default — one thread per hardware thread, ten here. Asked (2026-09-26)
whether fewer threads would be preferable, since efficiency is much higher at low counts. Measured
rather than argued: the same ladder, the same upload path, three isolated stores, one pinned
setting each, verified in each worker's environment before the run.

| leaves | 1 thread | 2 threads | 10 threads | 2 vs 1 | 10 vs 1 |
|---|---|---|---|---|---|
| 35,290 | 4.1 s | 3.6 s | 2.6 s | 1.14x | 1.58x |
| 70,580 | 10.6 s | 6.1 s | 4.1 s | 1.74x | 2.58x |
| 141,160 | 30.4 s | 16.8 s | 8.4 s | 1.81x | 3.63x |
| 282,320 | 116.4 s | 60.3 s | 24.8 s | 1.93x | 4.70x |
| 564,640 | 473.5 s | 242.4 s | 118.8 s | 1.95x | 3.98x |

**The gain grows with size, which is Amdahl's law visible directly.** Below ~70,000 leaves the
serial parts — parse, reconcile, ingest and the worker's 2 s poll — are most of the elapsed time,
and threading the search cannot touch them. Rungs below 35,290 are dominated by the poll interval
entirely: there 1,000 leaves "loses" 0.75x and 10,000 "gains" 1.25x, which is noise and is marked as
such rather than published flat. The 10-thread gain is not monotone either: 4.70x at 282,320 and 3.98x
at 564,640.

**Efficiency is a ratio, not an objective.** Speedup / threads is maximised trivially at one
thread, where it is 100% by definition; it measures how well the cores taken were used, not whether
the outcome was good. At 564,640 leaves two threads give 1.95x at 98% efficiency and ten give 3.98x
at 40%. **One thread wastes a near-free doubling** — it means 7.9 minutes of waiting instead of 4.0.

So there is no single best value, and the decision belongs to the deployment rather than to the
code: **latency** for one comparison favours more threads; **throughput** for a queue favours fewer
per build and more builds at once, which is where the efficiency argument is straightforwardly
right. `PHYLODELTA_THREADS` exists for exactly this. The *code* default stays "one per core", because a
single researcher waiting on a single upload is the common case and a library should not quietly cap
a dedicated machine; the *deployment* pins 2, because that is what these numbers describe.

**The first version of this table was measured wrong, and the explanation given for it was also
wrong.** Both are corrected here because the sequence is instructive.

The symptom was a 564,640 row where two threads appeared to give **2.44x** — superlinear, therefore
impossible for pure parallelism. That was attributed to thermal drift: the single-threaded run took
twenty minutes, so the machine must have been hot for the runs that followed. It was a plausible
story and it was never tested.

Tested, it is false. The same rung measured at 2 threads on a **cold** machine and again
**immediately after twenty minutes of saturating load** gives 262.6 s and 244.3 s — the hot run is
marginally *faster*, and macOS recorded no thermal or performance warning in either. Heat does
nothing here.

The real cause is that **the run labelled "2 threads" was executed with one thread.** It matches a
fresh single-threaded measurement to within 0.7% at 564,640 leaves, 1.4% at 282,320 and 1.9% at
141,160, and the ratio between the old and new 2-thread figures is 1.88x — precisely the 2-thread
speedup §34.7 measures. `PHYLODELTA_THREADS` is read by the *worker*, and `measure_thread_builds.py`
takes the thread count only to name its output file: it never asks the worker what it is actually
running with. A parameter that **describes** instead of **controlling** produced a correctly-formatted
file with the wrong label on it, and nothing anywhere said so.

So the 2.44x was not superlinear and was not a speedup: it compared two single-threaded measurements
taken under different conditions. The figures in this table are re-measured, each thread count
starting from an idle machine.

### 34.9 What the server needs, and the shape that matters

Measured in a throwaway store, sampling the worker process's RSS every 200 ms, at 2 and at 10
threads, both on an idle machine and against an idle baseline of about 70 MiB, so the two are directly
comparable.

| leaves | peak RSS (2 thr) | peak RSS (10 thr) | difference |
|---|---|---|---|
| 70,580 | 232 MiB | 234 MiB | 1% |
| 141,160 | 408 MiB | 409 MiB | 0% |
| 282,320 | 710 MiB | 709 MiB | 0% |
| **564,640** | **1,316 MiB** | **1,292 MiB** | **-2%** |

**The thread count barely affects memory, and an earlier version of this section said the opposite.**
It reported *"fewer threads use 25-39% less memory"* and offered that as a second reason to prefer
two, reasoning that the per-thread scratch buffer is allocated eight fewer times. Measured properly,
the difference is at most 3% from 17,645 leaves up, in no fixed direction: the scratch buffers are small against the memory-mapped columns, which is
what the *original* prediction said before it was overturned by a bad measurement and then
overturned back.

The 25-39% came from a 2-thread figure of 776 MiB that no fresh run reproduces — they give 1,242 and
1,316 MiB — and which belongs to the same contaminated campaign as §34.8's mislabelled thread counts.
Comparing it against a 10-thread figure from that same campaign produced a saving that is not there.

So the case for two threads rests on **efficiency alone** (§34.8), which is sufficient: 1.95x at 98%
against 3.98x at 40%. Memory is not an argument either way.

**Quadratic in time, linear in memory.** Every doubling of leaves roughly doubles the marginal
footprint — 1.89x to 2.13x from 17,645 up —
because the pruning bound (§15.1) means the search never materialises an n x n matrix — it holds
the two trees' columns, which are memory-mapped, and one scratch buffer per thread.

That is the sharper contrast with the alternative, and worth stating beside §34.13: building trees
of this size by neighbour-joining would need **~466 GiB** of distance matrix at 500,000 taxa. The
comparison of two such trees needs **1.3 GiB**. The quadratic cost is paid in time, where it can be
waited out, rather than in space, where it cannot.

An older measurement, §17.1, recorded 568 MiB peak for correspondence alone at 282,320 leaves,
single-threaded. The fresh whole-build figures at that rung are 710 and 709 MiB for 2 and 10 threads,
which is the correspondence figure plus the rest of the build — and no longer the neat
single-threaded-in-between pattern the contaminated numbers appeared to show.

**One discrepancy, and the guess about it was also wrong.** The 564,640 rung once read **196.4 s** in
one store against **339.5 s** in another. Page-cache warmth was offered as the likely cause and, like
the thermal explanation above, was never isolated; an unverified thread count was at least as likely.
The campaign reads each build's threads back from the pair, and neither figure survives: 242.4 s at 2
threads (Table 8), and 118.8 s at 10.

### 34.10 What the design costs

In the table, not a footnote. PhyloDelta requires a server, pays 2.0-242.4 s of precompute before
first view, never transfers the whole tree, cannot work offline from a file, and fixes the
comparison at build time. Phylo.io needs none of that.

### 34.11 The first run measured the wrong thing

**The entire first ladder was invalid, and it looked fine.** Phylo.io's bundle constructs its
workers with `new Worker(new URL(..., import.meta.url))`, which webpack resolves **relative to the
page**. The driver page lives under `/harness/`, so the chunk was requested at
`/harness/src_worker_bcn_js.phylo.js` and 404'd. A failed Worker construction surfaces only as a
console error: the application simply never finishes computing, and paints perfectly.

So the first ladder timed phylo.io *rendering two trees* against PhyloDelta *rendering a
comparison*, and reported it as like-for-like. Every figure was generous to phylo.io — 1.8 s became
19 s at 2,500 leaves once the comparison ran, and its heap at 1,000 leaves went from 3.9 MiB to
26.1 MiB. The reported ceiling moved from 141,160 leaves down to 17,645.

It was found only because the *accuracy* study needed those same scores and reported "0 clades
scored", which was too obviously wrong to ignore. Had that study not been planned, a comfortable
and entirely false table would have gone into the thesis.

**Three further measurement faults, all found the same way — by chasing a number that looked odd
rather than banking it:**

* **A degradation that did not exist.** The first ladder, at n=1 per cell, reported PhyloDelta at
  2.7 s and 3.6 s on the top rungs. A direct probe could not reproduce it — the API slice is
  **6-10 ms at every rung including 282,320** — and six samples per rung are flat. Single samples
  at sub-second scale were measuring the laptop.
* **`page.waitForFunction(fn, {timeout})` puts options in the THIRD argument.** Passed second they
  are the page function's argument, so the 30 s default was in force throughout. It changed no
  outcome, but only by luck.
* **A float32 comparison at 1e-9.** The correspondence column is stored float32 and phylo.io
  computes in float64, so 86 clades appeared to have *beaten* an exhaustive search — impossible by
  construction — and the miss count was inflated from 29 to 280. The largest bogus excess was
  2.9e-8, below float32 epsilon.

### 34.11a What the environment table has to say, and why

The table is not a formality; three of its rows change how a claim reads, and two were missing until
the results were finished and checked over.

* **phylo.io 2.2.5.** Several findings are statements about someone else's tool — where its comparison
  stops inside a budget, that "Highlight BCN" throws. Those are facts about **a version**, and a release
  that fixes them would not make this work wrong but would make quoting it without the version
  misleading. It was absent from the table while the findings were already written down.
* **Headless Chrome, throughout.** Rendering headless is not identical to rendering in a visible
  window, and these are partly rendering measurements. It applies equally to both tools, so the
  *comparison* stands; the absolute paint figures would need re-taking in a headed browser before
  being quoted as what a user sees. Also absent.
* **`--max-old-space-size=8192`, for both tools.** The heap cap decides *where* a tool fails, so every
  limit in Table 1 is a statement about the tool at an 8 GiB cap rather than at Chrome's default, and
  Table 4's at 16 GiB. This was documented in `browser.mjs` and not in the table a reader sees.

**Power state is recorded and was AC at both ends of the campaign.** Every claim in §34 is a claim
about **shape**: flat against growing, completes against does not, ratios between 15x and 1,409x. The
first draft of this section called an uncontrolled power state "a real gap", and it was not.

The OS version and the commit are read from the machine when the tables are generated, not written
down. A hand-copied commit is wrong from the next commit onward, which is the whole reason
`make_tables.py` exists — and the first version of this row had a literal SHA in it, plus a macOS
version off by one from confusing the build number for the release.

### 34.11b Re-measured against the current release, and what that found

The whole comparison was re-run against **phylo.io 2.2.5** (2026-01-30), the current release, on a
store rebuilt from scratch. That run's figures, quoted in this subsection, are superseded by §34.20. They are indistinguishable from the 2.1.1 campaign — 199.1 s
against 199.4 s to complete the comparison at 10,000 leaves, 1,126.7 MiB against 1,126.7 MiB, the same
ceiling — which is what `api.js` and `worker_bcn.js` being unchanged predicts. The point of running
it is that the prediction is now a measurement.

`serve.mjs` takes the phylo.io path from `PHYLOIO_HOME`, so the version under test is a property of
the run rather than an edit to the harness.

#### What the re-run actually caught

Not a difference between releases: **three parameters that described a run instead of controlling
it**, in one day.

* `measure_thread_builds.py` took the thread count as an argument, used it to name its output file,
  and never asked the worker what it was running with. It recorded a 1-thread run as 2 threads,
  which stood for three days and produced the "superlinear, therefore impossible" anomaly that
  §34.8 explained with thermal drift that does not exist.
* `bcn_accuracy.py` documented a third argument for the store and then read `config.STORE_DIR`,
  so pointing it at another store silently measured the default one. This one failed loudly, with
  a `FileNotFoundError`, which is why it cost minutes rather than days.
* `make_tables.py` took Table 9's "10 threads" column from `server_build.json`, on the assumption
  that the benchmark store had been built with the default count. The assumption became false the
  moment the store was rebuilt at 2 threads, and the table then printed a 2-thread run under a
  heading saying 10.

The shape is the same every time, and the middle case is the instructive one: **a parameter that
only labels is a parameter that will eventually label wrongly, silently, in a file that looks
perfectly well-formed.** The loud failure cost nothing. The quiet ones cost days and put a wrong
number in the design record with a confident explanation attached to it.

The fix is structural rather than careful: every built pair now records, in its own notes and served
on its summary, the **resolved** thread count the correspondence search actually used — not the
configured setting, because 0 means "one per hardware thread" and a later reader cannot expand that.
`measure_thread_builds.py` reads it back and refuses to write anything if it disagrees with what was
asked for. An artefact that states how it was made cannot be mislabelled by the intent of whoever
launched it.

#### A limitation partly closed, unplanned

The accuracy study reached **10,000 leaves** at 95.8% exact-match (95.3% in the campaign), where §34.12 records it as
established only to 5,000. The extra rung came free with the re-run.

#### And one methodological hole found the hard way

The laptop suspends after **one minute** of inactivity on battery, and a `sleep 1200` in a chained
run was observed taking 58 minutes. Unattended long runs were therefore being interrupted, and
`perf_counter` counts wall time. Everything since is wrapped in `caffeinate -dimsu`. How much of the
earlier campaign this affected is not known, which is itself a reason the re-run was worth doing.

### 34.12 Limitations

* **Phylo.io at n=1** at most rungs, n=3 at 17,645 to 70,580; PhyloDelta at n=6. Its comparison is
  not deterministic (§34.4), so the n=1 accuracy rows are one draw each.
* **Heap figures in Tables 1 and 3 are main-thread only.** `Runtime.getHeapUsage` reads one
  isolate, and their comparison runs in a Worker with its own heap. Where the comparison does not
  finish the figure reflects only the parsed trees, which is why it drops at 17,645. Table 4's
  whole-renderer RSS is the honest memory number.
* **Peak RSS is sampled every 2 s**, so Table 4's figures are lower bounds and their ordering
  (10,392 MiB at 141,160 vs 10,289 MiB at 282,320) should not be read as meaningful.
* **Rungs above 17,645 leaves are synthetic** — nested relabelled copies of the real pair,
  preserving depth and imbalance (564,640 leaves reaches depth 207/474). Real MLST data stops at
  27,962 (clostridium). They are used for performance claims only, never for accuracy. The thesis
  sentence must say *realistically-shaped synthetic trees*, not imply real data at that size.
* **Accuracy measured to 10,000 leaves only**, because beyond that their comparison does not finish
  inside the 600 s the accuracy runner allows, so the miss-rate trend is established over a narrow
  range. (It read 5,000 until the re-run of §34.11b, where the extra rung came free.)
* **Two runners at the tag have defects, recorded and since fixed in §34.21**: `ceiling.mjs` hangs
  after its deadline, and `endurance.mjs` does not give the comparison its 30 minutes.

### 34.13 Why 500,000 leaves is not tested with real data

The target scale cannot currently be reached with real MLST input, for two independent reasons:

* **NJ/UPGMA are O(n^2) in memory.** A 500,000-taxon distance matrix is ~466 GiB at float32 against
  24 GiB of RAM, and the NJ loop is ~1.2e17 operations. rapid-NJ accelerates the *search*, not the
  matrix. The practical ceiling on this machine is ~60-70k taxa — and the largest real tree here,
  `salmonella-100k-goeburst`, is 62,038 leaves, already at it.
* **There are not 500,000 distinct leaves to have.** Leaves are sequence types: 26,629 vibrio
  isolates collapse to 18,831 STs, 38,597 clostridium to 31,419. With 7-locus MLST the count is
  bounded at tens of thousands however many isolates are added.

Reaching 500k real leaves requires **cgMLST**, where nearly every genome is its own type, and a
method that does not materialise a distance matrix — goeBURST/MST over single-locus-variant links,
which is PHYLOViZ's own approach and near-linear with hashing. Recorded as the route, not taken.

### 34.14 Navigating, once the comparison is open

*Its finding about Phylo.io's "Highlight BCN" — that it fails in most page loads — was a sampling
error, corrected in* Corrections *(v0.3.0): the jump throws only where a clade's counterpart is the
other tree's root.*

Everything above measures getting *to* a comparison. This measures moving around inside one, and it
is the half where phylo.io has the structural advantage: it holds the whole tree, so navigation is
local work, while a panel here holds a few hundred nodes and asks the server for the rest. If the
design's cost shows anywhere, it shows here. Tables 15 and 16 carry the figures.

**Three operations, because both tools offer all three**: expand a collapsed clade, return to the
previous view, and find a node's counterpart in the other tree. Measured only at rungs both tools can
load — phylo.io finishes a comparison inside the 600 s budget only up to 10,000 leaves, and without a
completed comparison there is no correspondence for a jump to use.

**Both tools are driven one layer below the click.** phylo.io's context-menu items call
`container.trigger_(action, node.data, node)`, so that is what the harness calls; the counterpart here
is the action *this* app's menu items call (`focus`, `back`, `focusWithContext`), reached through a
seam `ComparisonView` exposes for the harness. Synthesising a click on a WebGL canvas would have
charged hit-testing to one side and not the other, and calling phylo.io's d3 handler directly would
have done the same in reverse. What is excluded is identical for both: opening a menu and pressing an
item.

**What the operations are not is equivalent in what they reveal.** phylo.io holds the whole tree and
so expands clades of up to 1,000 leaves, drawing all of them; the targets here are the wedges in the
current slice, and expanding one draws about fifty tips. phylo.io therefore does *more* drawing per
operation at these sizes, which is the navigation counterpart of the asymmetry already recorded in
§34.3: this design holds less and draws less, and both are the design rather than a win.

#### The measurement is quantised to one animation frame, and the published gap is one frame

**This bounds what Table 15 can be read to say, and it was found after the figures were published.**
`window.__step` stops its clock only after the built tree's identity has changed *and* two nested
`requestAnimationFrame` callbacks have run. The double frame is there for a good reason — a reading
taken after the last script statement is taken before the browser has painted — but it puts a
**mandatory 16.7–33.3 ms** inside every sample at a 60 Hz refresh, and it quantises the result to the
frame.

Every published figure is a frame count:

| measurement | value | frames at 16.67 ms |
|---|---:|---:|
| PhyloDelta, 1,000–17,645, this campaign | 48.8–49.5 ms | 3 (50.0) |
| phylo.io, 1,000–10,000, this campaign | 30.6–32.8 ms | 2 (33.3) |
| PhyloDelta, 1,000–10,000, the previous ladder | 65.8–66.0 ms | 4 (66.7) |
| phylo.io, 1,000–10,000, the previous ladder | 63.5–64.3 ms | 4 (66.7) |
| PhyloDelta, 17,645, the previous ladder | 49.3 ms | 3 (50.0) |

**So the difference between the two tools is one frame or none, and the difference between ladders
is one or two.** One ladder reads as phylo.io being 58% faster, another as 3%, and the campaign has
returned to the first: 31 ms against 49 ms. Neither is a measurement of how much work each tool does
— both are counts of how many frames elapsed before the detector was satisfied, and a 2 ms
difference in real work flips a sample by a whole frame depending on where it falls against the
boundary. **The claim that phylo.io is faster at navigation is withdrawn**: the harness cannot
resolve it. Nor can a navigation here be called "within one frame": every median is 3 frames, of
which the detector itself accounts for up to 2.

What survives is the part the frame floor makes *stronger*, not weaker: both tools respond in well
under the 100 ms that an interaction is allowed, and for this design that is the claim worth making —
the floor is the display, not the tool. The per-request figures also survive, because they come from
Resource Timing rather than from the frame clock: 3.2–3.5 ms for an expand's slice and about 3 ms for
a jump's, which is what supports "the difference is not the network".

**The harness is deliberately not changed.** Its numbers are what every published row was measured
under, and re-timing navigation would mean re-running five rungs and two tools to replace one claim
that is better simply withdrawn. The quantisation is documented instead.

**The sample unit is an operation, not a page load.** One `browser.newPage()` and one `goto` per tool
per rung — ten page loads in the whole run — with up to 3 discarded warm-ups and 8 measured
operations inside each. "phylo.io's jump failed in 15 of 16 page loads" is therefore the wrong unit
for the same finding: in the campaign its jump produced a sample in **0 of 8 operations at each of**
1,000, 2,500, 5,000 and 10,000 leaves.

#### Three measurements had to be discarded first

Recorded because each produced a plausible number that was wrong, and the pattern is the one this
project keeps meeting.

* **The completion test fired too early.** Waiting for the navigation path to change reports success
  while the *old* tree is still on screen: the path updates synchronously and the slice has not been
  applied yet. That gave ~45 ms for something that takes ~49 ms, and would have reported a cache hit
  as instant. It now waits on the built tree's object identity, which changes on every applied slice,
  cache hit included.
* **A non-moving action sat on a deadline.** A jump whose widened ancestor is already the current root
  legitimately does not move the view; the first version waited 60 s for it and put that in a median.
  Non-movement is now reported as non-movement.
* **Cached and uncached were measured in separate browsers**, and the *uncached* run came out three
  times faster — 46 ms against 125 ms, its fetches at 6.5 ms against 38 ms. A cache cannot slow down
  the operation it serves, so the variable was order: the first run paid for a cold server and the
  second inherited a warm one. They are now interleaved in one page against the same target, with the
  uncached pass **first**, so any residual warming works against the cache rather than for it.

#### What the cache bought: the round trip, which was not the cost

On a cache hit the network cost of a navigation is **0 ms** — the cache does exactly what it is for —
and the navigation takes the same total time as with the cache emptied. Most of a ~49 ms
navigation is building the tree and drawing it and the frames of the detector; the slice is 3.2–3.5 ms.

Two consequences worth stating plainly. The cache is **not** a performance improvement, and §35 says
so; it removes a needless request. And every figure in Tables 1–14 was measured with no caching at
all, which makes them a floor rather than a best case.

#### phylo.io's cross-tree jump works only sometimes

All 32 attempts of the navigation run failed, at each of the four rungs with a comparison, with
`Cannot read properties of null (reading '_children')` — and that was **n=1 page load per rung**, which
turned out to matter. Over eight loads each of one 1,000-leaf pair, 2.1.1 failed in all eight (0 of 80
attempts) and 2.2.5 worked in one (3 of 120 attempts). An earlier version of this section said the
outcome is decided per load and then holds for that load. **It is not all-or-nothing**: the one load
where 2.2.5's jump worked succeeded on 3 of 15 attempts.

So the claim is "fails in most loads", not "does not work". The first version of this section said
the latter, from a run that could not have distinguished them.

The mechanism, because this is a claim about someone else's tool. `api.js` builds **two separate
models** from the BCN worker's reply — `new Model(e.data[0].data, …)` and `new Model(e.data[1].data,
…)` — but the `elementBCN` references inside the first reply point at *that reply's* embedded copy of
the second tree, not at the model built from it. `getHierarchyNodeFromModelNode` compares by object
identity, finds nothing, and returns null; `expandToRoot` hands that null to
`apply_collapse_from_data_to_d3`, which reads `_children` on it. The target objects are parentless,
which is the observable symptom of being detached from either model.

Which also explains why it is conditional. Identity between the two halves of one worker message is
a property of how the structured clone is rebuilt, not something the code establishes — so it
sometimes survives into the new models and the lookup finds its target. Mixed outcomes within one
load do not fit that explanation neatly, so it stands as the likely mechanism and not an established
one.

Checked rather than assumed: the menu item "Highlight BCN" at `viewer.js` line 1175 is the **only**
caller of that action, it is invoked with the arguments used here, and the failure reproduces on an
untouched freshly-loaded pair — so it is not an artefact of the harness having collapsed something
first.

**And checked against the current release.** The comparison used 2.1.1 (a 2025-07-02 checkout);
**2.2.5** shipped 2026-01-30, three releases later. `api.js` and `worker_bcn.js` are unchanged between
them, the BCN branch of `trigger_`, `expandToRoot`, `getHierarchyNodeFromModelNode` and
`apply_collapse_from_data_to_d3` are byte-identical, and the measured rates match. Across the rest of
the source the changes are a collapse-by-colour feature (`container.js`), colour palettes
(`model.js`), empty-metric colour fallbacks (`viewer.js`), colour input handling (`utils.js`) and
`==`→`===` plus two commented-out zoom calls inside click handlers (`interface.js`). The built bundle
grows 29.9 KiB, 0.38%. Nothing touches layout, draw volume, or the comparison itself.

**The ceiling was then confirmed on 2.2.5 directly, not inferred.** At 17,645 leaves its comparison
also fails to complete inside a 600 s budget. That one result is what the whole of §34.2 rests on, and
a diff — however clean — is an argument rather than a measurement, so it was run.

This sharpens the comparison rather than softening it. The cross-tree jump is the operation this
design is most open to criticism over: the counterpart is in the other tree, the panel has never held
it, and finding it costs one request, `/slice?around=` (§40). It is also the operation the comparison tool
manages only sometimes.

### 34.15 Does the chosen metric change what a build costs?

§9 says several metrics cost little more than one, because correspondence is shared and is the O(n²)
step. Measured, that is **true at the top of the ladder and misleading in the middle**, and the
answer reverses with size. Tables 17 and 18 carry the figures.

`rf` and `rf-treediff` are free at every scale: together 3.0 s of a 295 s build at 564,640 leaves.
`triplet` is not. At 141,160 leaves it costs **12.3 s against 14.5 s for all the shared work**,
very nearly doubling the build. By 564,640 it is back down to 18%, because the shared work grows
quadratically and the metric is near-linear, so correspondence overtakes it — but between roughly
17,645 and 141,160 leaves, which is where every real tree in this project sits, the metric is the
dominant cost rather than a rounding error.

The claim §9 should make is about the *shared* work, which is what is actually shared. "Metrics are
cheap" is a property of the two RF implementations, not of metrics.

**Measured from the worker's own per-metric log lines, not from wall-clock differences between metric
sets.** The three sets are uploaded in a fixed order, so the `+triplet` build is always last, and the
first pass showed it at a suspiciously uniform 1.7–2× the others at every large rung. That is the
shape of an ordering artefact, and the same trap had already produced a wrong answer earlier the same
day in §34.14, where cached and uncached navigation were measured in separate browsers. Per-metric
timings carry no such confound.

Table 17's shared work at 564,640, 238.4 s, now agrees with Table 9's 242.4 s build. The gap that used
to stand here, 256 s against 493 s, does not reappear on stores whose thread counts are read back; its
cause was never isolated.

#### The cross-check that matters more than either timing

`rf` and `rf-treediff` agree **exactly at all ten rungs**, 1,062 at 1,000 leaves through 436,800 at
564,640 with `rf-treediff` at half of each (§34.19) — two different algorithms, over different representations, by different authors, one of them
the reference implementation of the paper this project follows (§1.10). Twenty builds, twenty
agreements. A disagreement would have meant one of them was wrong, and three of the five RF
implementations examined for this project return wrong answers on real input (§1.10), so this is not
a formality.

#### A gap this exposed: a metric that fails was not reported to the uploader

When a metric raised, the pipeline logged it to stderr and **continued**; the comparison finished
`ready` with that metric simply absent, and `status` carried no error. Asking for `triplet` and
receiving a ready comparison without it was indistinguishable, from the API, from never having asked.
Refusing by name was honoured at the *query* — `GET /comparisons/{id}?metric=triplet` says what is
there instead — but the uploader who asked for it was told nothing, minutes later and in another
process. Fixed in §36.

### 34.16 The claim as bytes over the wire

Everything above this measures a *consequence* of the transfer — time, memory, drawn elements. The
thesis sentence is about the transfer itself: **the server should send a summary sized to the viewport
and never the whole tree.** That quantity was the one thing not measured. Table 12 gave a slice's size
with nothing to compare it against, and Table 8's "bundle size" is the upload. Table 19 is the
measurement.

At 564,640 leaves phylo.io must transfer **33.8 MiB** of tree and had drawn nothing after 30 minutes;
this frontend transfers **27.7 KiB** and shows the comparison. The data column is flat across the whole
ladder — 26.2 KiB at 1,000 leaves, 27.7 KiB at 564,640 — against a download that grows linearly. The
ratio reaches 1,252x and has no ceiling, which no other table here can say.

**Measured from the wire, not from `stat`.** File sizes on disk are a good estimate and a bad
measurement: they miss headers, miss the application bundle entirely, and cannot see a request nobody
predicted. Every response is counted through Playwright's `request.sizes()`, on `requestfinished`
rather than `response` — `sizes()` reports a body of 0 while a response is still streaming, which at
34 MiB is all of it.

**Both application bundles are counted, in their own column.** This is the trap §34.3 and Table 2
exist to warn about: quoting 6 KiB slices against a whole-tree download while ignoring that this
frontend also ships a bundle would compare a partial cost against a total one.

#### Two predictions the measurement overturned

Recorded because both were stated before measuring and both were wrong in the same direction — from
reasoning about the design instead of counting.

* **"PhyloDelta probably loses on total bytes at the smallest rungs."** It does not; it wins at every
  rung, including 1,000 leaves. phylo.io's bundle is **7.89 MiB** — `phylo.js` at 3.81 MiB plus worker
  chunks of 2.74 and 1.36 MiB — against 0.49 MiB here. The total ratio never falls below 15x, and the
  bundle, not the tree, is what dominates phylo.io's transfer below ~140,000 leaves.
* **"Two slices, so about 13.5 KiB."** It is 26.2 KiB, because a panel's first load is not two slices:
  it is `/me`, `metrics`, `datasets`, the comparison's status and summary, and then the two slices. The estimate was of
  the part that had already been measured, which is the easiest kind of estimate to be confident and
  wrong about.

#### What the table deliberately does not claim

Two caveats pulling in opposite directions, stated separately rather than netted off into one
comfortable number:

* **Compression is off**, because `serve.mjs` serves none — deliberately, so both tools face
  identical transport. It was expected to narrow the ratio, since Newick compresses well. It does the
  opposite; see §34.17.
* **In favour of it.** The figure includes a 7.4 KiB `datasets` catalogue whose size tracks **how many
  comparisons the store holds**, not tree size, and the benchmark store holds every ladder rung, so
  a single-comparison deployment transfers less than is shown.

Neither is large enough to disturb the shape, which is the finding: one side grows with the tree and
the other does not.

### 34.17 The same transfer under compression

The obvious objection to §34.16 is that nobody serves uncompressed, and Newick compresses well — so
the 1,252x ought to be an artefact of the transport. It is measured rather than argued: `BENCH_GZIP=1`
makes `serve.mjs` compress static files **and** proxied API responses, and the run goes to its own
results file so the two transports are never mixed in one column.

**Compression widens the gap**, from 1,252x to **1,409x** at 564,640 leaves. The reason is in the
compression ratios and not in the design: this frontend's JSON compresses **3.1x** — repeated keys, small
integers, a handful of short strings — while the Newick manages **2.7x**, because at that size it is
mostly unique labels and branch lengths, which is close to incompressible. Predicted wrongly, and
recorded as such: reasoning "Newick is text, text compresses" ignored that the thing it is compared
against is *also* text, and denser.

So **Table 20 is the production figure and Table 19 is the conservative one.** The write-up should
quote 19 and note 20, not the other way round — the claim does not need the larger number, and the
smaller one is the one taken under a transport neither tool was tuned for.

**The API is compressed in the proxy, not by FastAPI**, which ships no `GZipMiddleware`. Without that,
this run would have compressed phylo.io's Newick and left this frontend's JSON alone — a transport
difference reported as a design difference, in our own favour. That is the §34.3 asymmetry trap in a
new place, and it would have inflated the ratio further.

### 34.18 Sized to the viewport: the half that was never measured

Every table before this one shows the payload ignoring the **tree**. None showed it following the
**window**, and the claim is "sized to the viewport" — so the word *sized* was unsupported. The
distinction is not pedantic: a server that returned a fixed fifty leaves whatever the window would
satisfy every other table here while not doing what the design says.

Table 21 is a grid, so the two are separable: down a column, 32x more leaves costs *slightly less*
(59.1 KiB against 57.7 KiB, which is label lengths); across the rows, a panel from 210 px to 3,010 px
takes the budget from 50 to 225 tips and the payload from 14.7 KiB to 59.1 KiB.

The pleasing part is a check nobody designed: above the floor, the measured ratio of panel pixels to
budgeted leaves settles at about **14** — `PIXELS_PER_LEAF`, recovered from the wire rather than
asserted.

#### What it also shows, which is less flattering

**The steps are coarse.** `readableBudget` rounds to 25 leaves at 14 px each, so the payload only
changes every ~350 px of panel; with the 40-leaf floor, every window from 400 to 1,000 px gets the
same 50 tips. "Sized to the viewport" therefore holds at a granularity of ~350 px, and across the
ordinary range of laptop windows the payload is in practice **constant**. The quantisation is
deliberate — a settling layout must not cost a request (§29), and the measured reason for it was a
panel reporting 600 px then 577 px on load — but the honest statement is "sized to the viewport in
steps", not "proportional to the viewport".

**And a sampling error worth keeping.** The first run used evenly spaced heights of 400–1,000 px and
reported an identical payload four times. That reads as the payload ignoring the viewport, which would
have been a much worse finding than the truth: all four heights sat inside one quantisation bucket. An
evenly spaced sample of a step function measures the sampling, not the function — the heights were
re-chosen to cross the steps.

---

### 34.19 The distance against implementations that share nothing with this one

`rf` was already checked against `rf-treediff` at every rung (Table 18), and that check was worth
less than it looked. TreeDiff is the reference implementation of the paper this backend follows, so
the two share a **definition** as well as an answer: had the definition itself been wrong, the table
would have looked exactly the same. Agreement between two implementations of one paper establishes
that the code is faithful, not that the quantity is the one the field means.

**Evidence.** The same five pairs through DendroPy 5.1.0 and ETE3 3.1.3, rooted, both trees
reconciled to their shared leaf set (Table 22):

| leaves | `rf` | `rf-treediff` | `rf-treediff` x2 | DendroPy | ETE3 |
|---:|---:|---:|---:|---:|---:|
| 1,000 | 1,062 | 531 | 1,062 | 1,062 | 1,062 |
| 2,500 | 2,438 | 1,219 | 2,438 | 2,438 | 2,438 |
| 5,000 | 4,414 | 2,207 | 4,414 | 4,414 | 4,414 |
| 10,000 | 8,226 | 4,113 | 8,226 | 8,226 | 8,226 |
| 17,645 | **13,650** | 6,825 | 13,650 | **13,650** | **13,650** |

**The clade sets are confirmed and the convention is isolated.** All four find the same clades
shared and the same exclusive; TreeDiff halves the symmetric difference, this store did until the
decision below, and the two general-purpose libraries do not. Neither convention is wrong — Robinson and Foulds' own
definition is the unhalved symmetric difference, and halving is common in the literature that
follows — but the thesis has to state which it reports, because a reader checking 6,825 against a
published figure for these trees would find it off by exactly half.

**Two settings decide whether the comparison is like-for-like**, and both fail as a near-miss rather
than an error. *Rooting*: this store counts rooted clades; ETE3 unroots by default and DendroPy's
unrooted mode gives 1,044 against 1,062 at 1,000 leaves. *Reconciliation*: handed the 17,645 pair as
it sits on disk, DendroPy returns 13,654 rather than 13,650, because ST 211 is in the UPGMA tree
only (§2.6) — four bipartitions' difference, from a single unshared leaf.

**Decision — withdrawn, and replaced.** The first decision taken here was to *keep* the halved
convention and document it, on the grounds that changing it would move every published figure for a
cosmetic gain. That was wrong, and it was wrong on a fact that was already on the page: **the thesis
defines RF as the full symmetric difference**, `|C(T1)\C(T2)| + |C(T2)\C(T1)|`, and states the
identity `rf = |{c in C(T1): s(c)<1}| + |{c in C(T2): s(c)<1}|`, which evaluates to 13,650 for this
pair. A convention the document contradicts is not a convention, it is a defect; "it would move the
tables" is a reason to be careful, not a reason to be wrong.

**The normalisation was worse, and independent of the convention.** `rf_normalised` divided the
*halved* RF by the maximum of the *full* RF:

| | v1 | v2 |
|---|---:|---:|
| `rf`, vibrio NJ vs UPGMA | 6,825 | **13,650** |
| `rf_normalised` | 0.193 | **0.387** |
| ceiling of `rf_normalised`, any input | **0.5** | 1.0 |
| two unrelated trees (clostridium vs vibrio) | 0.4999 | **0.9999** |

A ratio that cannot reach 1 is not a normalisation, and the test that should have caught it asserted
`rf_normalised > 0.49` for two near-unrelated trees — reading the arithmetic ceiling as
"near-maximal". A bound written to an observed value instead of to the promise, which is the failure
mode this project has recorded twice before, and it held for as long as the defect did.

**What changed.** The `rf` metric is at **version 2**: `rf` is the full symmetric difference and
`rf_normalised` is `rf / max_rf`, with `max_rf` the internal clusters of both trees after
reconciliation, each root excluded — the root's clade is all taxa and is shared by construction, so
leaving it in would cap the ratio below 1. The value matches ETE3's own `max_rf` (35,286 for this
pair) rather than being asserted.

**TreeDiff still halves it**, so `rf-treediff` is now a *different quantity* and says so in its
manifest: the invariant is `rf == 2 * rf-treediff`, in the plug-in description, in Table 18's
generator, and in `test_rf_conformance.py`. Written as a factor at each site rather than normalised
away inside a helper, because the value of that file is that the two sides were derived
independently and a silent doubling would hide exactly the mistake it exists to catch. §2.6's
conformance gate of 6,825 stands as **TreeDiff's** number.

**Stored results are refused, not re-labelled.** v1 and v2 write byte-identical files and differ
only in what the scalar means, so `format_version` cannot see it: a reader that trusted the layout
would serve a v1 distance under a v2 label. The metric's own version is now recorded per pair and
checked on read (`_check_metric_version`), naming the metric, both versions and the remedy. The
catalogue was rebuilt with `phylodelta build-all`; the deployment needs the same.

Neither external library becomes a dependency: `bench/harness/rf_external.py` carries the
throwaway-environment recipe and runs once.

### 34.20 One campaign, from one tag

The tables quoted `801f465`, which sits on `origin/search-by-name` and is no ancestor of `main`: the
history here restarts at `2808b85`. So no commit a reader can reach from `main` produced them, and
Table 23 said "b31de35 + uncommitted changes" on top. `bench/harness/run_campaign.sh` is the answer:
every measurement, in order, from a fresh clone of the tag `v<VERSION>`.

**The version under test was checked on 2026-11-01.** npm publishes it as `phyloio`, not `phylo-io`,
and `latest` is 2.2.5 (2026-01-30). GitHub's `master` ends at the 2.2.5 commit, though its newest git
tag is only `v2.2.3`, and no other branch is newer. `bench/vendor/phyloio-2.2.5` is identical to the
npm tarball. The vendored copy is gitignored, so the campaign takes it from `PHYLOIO_HOME` and records
a hash of its `dist/`.

**The run refuses rather than labels.** `campaign_env.py` will not start on a dirty tree or off the
tag, and reads the Environment block from the machine into `results/environment.json`, so the tables
can be regenerated later from any checkout and still name the commit that measured them. It reads
everything again at the end and refuses if anything moved, because Chrome updates itself. Results
left from an earlier campaign are deleted first, so a step that fails cannot be filled by an old
figure. The one exception is 2.1.1's probe, which cannot be re-measured against this release. Thread
counts are read back from each pair (`tools/bench_build.py`), and no answer is now a refusal: the
check used to pass when a pair reported nothing.

**Faults found while preparing it**, each of which would have reached a table:

* `endurance.mjs` took the largest `--type=renderer` on the machine, so any other Chrome open during
  the 30 minutes would have been reported as phylo.io's memory.
* `rf_external.py` carried PhyloDelta's values as a literal dict and the ETE3 version as a string, so
  Table 22 compared the libraries against a copy of an old result. It now reads the campaign's builds
  and the installed versions.
* `make_tables.py` counted a result file as an uncommitted change, so a clean clone would have
  reported itself dirty the moment it wrote anything; `phyloio_paint.mjs` likewise.
* Heap figures were divided by 1e6 at the source and converted afterwards; the runners now store bytes.
* Table 23 counted `querySelectorAll("*")` and Table 2 CDP's `domCounters`. Both use CDP now.

**The ladder, measured.** `tools/ladder_stats.py` reads the Newick text, not the parser.
Regenerating with the same seeds is byte-identical to the previous ladder in all 20 files. Depth
resolves the three figures that stood in the documents: the NJ trees run 79 to 207 and the UPGMA
trees 68 to 474, with the real pair at 176 and 443. So 443 was the real UPGMA tree, "79 to 191" the NJ
side without its top rung, and "79 to 474" a mix of the two sides. **"All ten are 100% shared" (§34.1)
is false from 17,645 up:** ST 211 is in the UPGMA tree only (§2.6) and every nested copy carries it, so
the leaves shared are 99.9943%, 32 unshared at the top rung. PhyloDelta reconciles this away; phylo.io
is handed it.

**Decision: the ladder stays as it was, and the figure is reported.** Removing the leaf would make the
rungs 100% shared at the cost of the 17,645 rung no longer being the real pair untouched, and of six
rungs no longer matching the previous campaign. Table 5 is unaffected: every rung it can use is pruned
from the shared leaves, so it is 100%.

### 34.21 The re-run: what moved, and why

The campaign ran from `v0.1.0` (`015f70b`) on 2026-11-01/02 against phylo.io 2.2.5. **Every changed
table cell is in `results/RERUN_LEDGER.md`**, machine-made from the two `TABLES.md`, because a list of
changes copied by hand would be the fault this campaign exists to remove. `results/RERUN_REPORT.md`
checks the thesis's claims against it. The headlines, old being the `TABLES.md` at the tag:

| table | quantity | old | new | reason |
|---|---|---:|---:|---|
| 1 | PhyloDelta open, 564,640 | 0.74 s | 0.21 s | old was one sample after a phylo.io attempt, new is the median of six |
| 1, 3 | PhyloDelta heap | 3.5 MiB | 3.6 MiB | not isolated; the app bundle also grew |
| 1 | phylo.io at 17,645, 35,290 | `failed` | paints in 8.5, 23.4 s | runner's limit; these rows now come from Table 23 |
| 1 | phylo.io at 70,580 | `failed` | paints in 74.9 s | the same, run after the campaign |
| 1 | phylo.io compare at 10,000 | 199 s | 201 s | run to run |
| 2 | PhyloDelta canvases | 14 | 16 | not isolated |
| 7 | PhyloDelta median, all rungs | 0.43–0.66 s | 0.19–0.22 s | not isolated; the campaign takes these first, on an idle machine |
| 4 | crash at 141,160 | 13.3 min, 10,877 MiB | 4.5 min, 10,392 MiB | not isolated |
| 4 | crash at 282,320 | 14.4 min, 10,715 MiB | 7.5 min, 10,289 MiB | not isolated |
| 5 | missed clades | 3.7–4.6% | 4.5–5.1%; 4.2–6.5% over five runs at 2,500 | phylo.io's retrieval is random |
| 5 | scored at 2,500 | 2,493 | 2,497–2,498 | the same; the root is never scored |
| 8 | build, 564,640, 2 threads | 262.6 s | 242.4 s | not isolated |
| 8 | build, 564,640, 10 threads | 251.0 s | 118.8 s | old column read the 2-thread store (§34.11b) |
| 9 | 1, 2, 10 threads, 564,640 | 496.2, 262.6, 125.3 s | 473.5, 242.4, 118.8 s | not isolated |
| 10 | 10 threads, 70,580 | 1.45 s, 4.48x | 1.44 s, 4.66x | run to run |
| 11 | peak RSS, 564,640, 2 and 10 thr | 1,242, 1,274 MiB | 1,316, 1,292 MiB | not isolated |
| 12 | slice median | 1.7–1.9 ms | 1.6–1.7 ms | not isolated |
| 15 | expand, phylo.io and PhyloDelta | 64, 66 ms (4 frames each) | 31, 49 ms (2 and 3) | frame quantisation (§34.14) |
| 15 | phylo.io jump at 1,000 | 62.9 ms from 2 of 8 | 0 of 8 | intermittent |
| 19 | data at 564,640 | 23.9 KiB, 1,451x | 27.7 KiB, 1,252x | the app now calls `/me` and `/status`, and `/metrics` grew from 3,272 to 6,672 B |
| 20 | data at 564,640, gzip | 7.4 KiB, 1,719x | 9.0 KiB, 1,409x | the same |
| 21 | panel at every window | 255–3,055 px | 210–3,010 px | the page around the panel takes 45 px more, so 1,400 px now buys 75 tips, not 100 |
| 23 | painted at 17,645, 35,290 | 2 of 3, 1 of 3 | 3 of 3 each | the old misses were the old runner's limit or machine state; not isolated |

**Why so many reasons say "not isolated".** The old tables were not produced by one commit, so most
differences have no single earlier state to diff against. Guessing is what §34.8 and §34.9 warn about.

**Chrome moved.** The campaign recorded 156.0.8078.47 and Chrome updated itself to 156.0.8078.74, 79
seconds later and before the first browser step. Every browser result reads .74. `campaign_env.py`
refused at the end, and that refusal stands in `environment.json`.

**Two runners have defects, found in the campaign and not fixed at the tag.**

* `ceiling.mjs`: `withDeadline` rejects at 660 s without closing the browser, and the process then
  never exits. The first pass needed Chrome stopped by hand, and the rungs from 70,580 up were
  re-measured, one process each. The first pass is in `ceiling_first_pass.json`. Its 660 s is also
  shorter than 70,580's paint plus 600 s, which is why that rung's outcome said nothing.
* `endurance.mjs`: it never passes a compare budget, so `load()` stops at 600 s inside a run described
  as 30 minutes, and `ok` then reads as completed. Table 4 reads `compareComplete` instead, and the 30
  minutes were then actually given to the comparison.

Both are fixed after the tag, and nothing published changes. `withDeadline` now lives in `browser.mjs`
and closes the attempt's browsers when it fires, for `navigation.mjs` and `transfer.mjs` too, which
carried the same wrapper. The ceiling attempt is derived from the steps it bounds, 840 s. `endurance.mjs`
passes its budget to `load()`, and its `ok` now means the comparison finished.

**Four checks ran after the campaign, from the same tag**, each in its own file: `accuracy_repeats.json`,
`phyloio_paint_extra.json`, `endurance_extra.json`, `phyloio_long_compare.json`. The last uses
`endurance.mjs` with the budget passed. `mast_memory.json` and `thread_builds_2_hot.json` were not
re-measured: the campaign does not produce them, they are kept from the tag's tree, and what cites them
is an earlier run's figure.

### 34.22 Nothing by hand: the checks after the campaign become steps of it

**Decision.** From v0.2.1 the campaign runs the checks that v0.1.0 ran by hand afterwards, as three
steps at its end, each writing its own file. `make_tables.py` writes the sentence under each from the
numbers, where v0.1.0's files carried a paragraph typed in.

**Why.** The full run of v0.2.0 (2026-11-07) showed what a hand-run check costs. `step_env` deletes the
previous results, as it must, so the four extra checks vanished from its tables. Four rows of Table 4,
its 30-minute sub-table and the paragraphs under Tables 5 and 23 were simply missing. And the typed
paragraphs had gone stale: the paint note still said the ceiling's limit was 660 s, a figure #24 had
already changed to 840 s. A claim that every table comes from one command on one tag has to include these.

**The steps.**

* `endurance_extra`: `endurance.mjs` at 17,645, 35,290, 70,580 and 564,640 leaves, 30 minutes each,
  to `endurance_extra.json`. Since #24 the runner gives the comparison itself the budget, so this is
  also v0.1.0's separate "comparison given 30 minutes" check (`phyloio_long_compare.json`). That check
  is not repeated, and Table 4 is one table of six sizes, its sentence counted from the rows.
* `paint_extra`: `phyloio_paint.mjs` at 70,580, to `phyloio_paint_extra.json`.
* `accuracy_repeats`: Table 5's pair at 2,500 leaves four more times. Each run writes to its own files
  (`BENCH_SCORES_OUT`, `BENCH_OUT`), so the campaign's run is neither overwritten nor read as another
  size. `tools/collect_accuracy_repeats.py` gathers all five into `accuracy_repeats.json`: misses, gaps,
  and how many clade scores each later run shares with the first.

A rehearsal (`CAMPAIGN_DRY_RUN=1`) runs each on its largest rung with a one-minute budget, so the chain
is exercised without its two hours. v0.1.0's files still build: the tables keep their old wording
where the old files are what they read.

**Found by the same run, and fixed before the tag.** The app fetched `/metrics` twice on opening. The
per-metric change (§52) added a fetch in `App`, beside the upload panel's own, and the response had
doubled with the new manifest fields. Table 19's data for opening a comparison rose from 26 to 47 KiB.
The panel now takes the app's list. On the production build that is 31.7 KB, against 45.2 KB.

### 34.23 The v0.2.1 re-run: what moved, and why

**What was run.** The whole campaign from a clean clone of `v0.2.1` (`3084237`), 2026-11-08 17:24 to
2026-11-09 00:16, all 34 steps in one command, Chrome unchanged throughout. `RERUN_REPORT.md` holds
the claims and the table-by-table figures, and `RERUN_LEDGER.md` every changed cell against the v0.1.0
re-run, which is the baseline because v0.2.0's results were never committed (§34.22).

**Most cells are noise**: Tables 1, 3, 6–11, 13, 16 and 21 move by a few percent, and the claims that
held in §34.21 still hold. What moved for a reason:

* **Phylo.io's budgets, not its behaviour.** 564,640 reads "over 840 s" where it read 660 s, the
  ceiling's deadline since #24. Table 4 is one table of six sizes from `endurance_extra` (§34.22), and
  no comparison finished in 30 minutes at any of them, as before.
* **Triplet costs twice what it did** (Table 17: 53.1 to 104.6 s at 564,640), because it runs
  `trip_sht_nodes` once per tree to colour both (§54). Table 17 gained the `mast` and `spr` columns:
  SPR 7.5 s at the top, MAST to 35,290 and refused by name above it (§50).
* **Opening a comparison costs about 7 KiB more**, raw, 1.5 KiB gzip (Tables 19 and 20). `/metrics`
  went from 6.7 to 13.7 KB and `/datasets` from 7.6 to 13.6 KB, describing five metrics, their
  colourings and references (§52), with a comparison per metric. It is a constant, the same at every
  size, but it puts every rung over 10 KiB gzip; the two slices stay at 3.5–6.0 KiB. Ratios fall with
  it, 1,252x to 994x raw at the top.
* **Phylo.io's single loads.** Its jump worked in Table 15's one load at 1,000 leaves, and in 3 of 8
  loads of the probe (27 of 120 attempts) where v0.1.0 saw 1. Its DOM count at 10,000 fell from
  10,166 to 7,891 with the paths unchanged. Both are its own variance; nothing in PhyloDelta touches
  them.

**Two generated sentences were wrong for the new numbers**, and were fixed in `make_tables.py` rather
than in the markdown:

* Table 17 set the widest metric set's shared work beside Table 9's `rf` build as "the same work". In
  v0.1.0 that held (238.4 s against 242.4 s); now the widest set's 258.1 s exceeds the whole `rf` build's
  245.7 s. The shared work is unchanged in scope (parse, reconcile, Jaccard correspondence, store;
  `pipeline.py` stops its clock before any metric), but over the four sets at 564,640 it took
  240.2–258.1 s, a spread v0.1.0's three sets (238.4–241.7 s) did not show. The most was in the widest
  set, which is uploaded last, so it may be an ordering cost rather than noise; with one build per set
  the run cannot tell. The sentence now compares the `rf` set, states the spread and says that, and
  names what is missing (no `rf` build, no shared-work figure) instead of reading another set.
* The jump note under Table 15 opened with "all 24 attempts failed, at each of the 3 rungs with a
  comparison", counting only the rungs that failed: there were four, and at 1,000 the jump worked.
  It said Table 15 "shows only the common outcome", and the first fix said "failed elsewhere", which
  took in 17,645, where no comparison finished and no jump was tried. Both sentences now read each
  rung's outcome from the same function that prints Table 15's cells: worked at 1,000, failed at
  2,500–10,000, no comparison at 17,645.

### 34.24 Five runs a rung, median and interquartile range, for both tools (v0.3.0)

*The supervisor, reviewing the system against Phylo.io 2.2.5: at least five runs per rung for
both tools, with median and interquartile range. Code: every browser runner, `make_tables.py`,
`run_campaign.sh`, `tools/measure_thread_builds.py`, `tools/reroot_targets.py`,
`harness/reroot.mjs`.*

**What was n=1 becomes five.** Phylo.io's figures were one load a rung, three at 17,645–70,580
(§34.12), and PhyloDelta's six. Now, at every rung where the tool runs:

| figure | runner | per rung |
|---|---|---|
| time to open, heap (Tables 1, 3) | `ceiling.mjs` (phylo.io), `repeat_phylodelta.mjs` (PhyloDelta) | 5 loads each, fresh browser for phylo.io, fresh page after a discarded warm-up for PhyloDelta |
| renderer peak (Table 4) | `endurance.mjs` | 5 loads each; PhyloDelta's renderer read by the same sampler, so Table 4 has a column for it |
| navigation (Table 15) | `navigation.mjs` | 5 loads each, interleaved; every sample of every load pooled |
| precompute (Table 8) | `measure_thread_builds.py` at 2 threads | 5 builds, `BENCH_BUILDS=5`; `build_s` is their median |
| re-root (Table 24, new) | `reroot.mjs` | 5 runs each |

**Outcomes are counted, not reduced.** Where phylo.io's comparison does not finish within its
budget, five loads are five outcomes and the cell says "did not finish in 5 of 5". A median is over
the loads that got that far, and the cell says how many did. The count was not lowered to save
time: the endurance step alone is up to five times 35 minutes at each of its sizes, and the
campaign's steps are resumable for exactly that reason.

**Median [Q1–Q3], inclusive quartiles** (`quartiles()` in `make_tables.py`): with five samples, Q1
and Q3 are the second and fourth, real measurements rather than values interpolated outside them.
Every repeated cell is printed in that one form, and every table's note states the count.

**First opening.** Beside PhyloDelta's load, Table 1 gains "first opening (precompute + load)": the
median precompute plus the median load. It is what the first person to open a new comparison waits
for, end to end, and the figure to set beside phylo.io's compare time when the precompute is not
assumed to have already happened. In `figures/time_to_interactive.csv` its band is the sum of the
two quartiles, which is said there: the two are measured apart, so there is no measured total to
take quartiles of.

**One CSV per thesis chart**, in `results/figures/`, written by `make_tables.py` from the same
results and committed with the results tag: `time_to_interactive.csv`, `browser_memory.csv`,
`data_transferred.csv`, `reroot.csv`, with a README naming every column. A chart redrawn from these
cannot drift from the tables.

**Re-rooting, both tools (Table 24).** From the action to the re-rooted comparison on screen with
its similarity colouring. Phylo.io: `trigger_("reroot", …)` on the clade, which re-roots the model
and calls `compute_topology_and_render_bounded_viewer(true)`; the clock stops when its similarity
worker clears `message_loader`, as the first comparison is timed. PhyloDelta: the path the re-root
dialog's confirm takes (`window.__phylodeltaApp.reroot`), covering the request, the build, the
app's own polling, and the new comparison's panels drawn. The same clade in both and in every run,
never the root or a child of the root, chosen once per rung by `tools/reroot_targets.py` — the left
tree's clade nearest a tenth of its leaves — and found in phylo.io by its leaf set; the node used is
recorded per rung. Each PhyloDelta run's new comparison is deleted afterwards, so five runs do not
leave five copies of the largest rung in the store.

**The jump is sampled across sizes** (Table 15), and the clades whose counterpart is the other
tree's root are counted and tried apart: the correction to §34.14's finding is in *Corrections*.

### 34.25 The v0.3.0 campaign: five runs a rung, and what they found

**What was run.** The whole campaign from a clean clone of `v0.3.0` (`a99d091`), 2026-11-13 01:37 to
2026-11-14 02:35, 35 steps in one command, Chrome unchanged, on AC at both ends. 25 hours, against
v0.2.1's 7: the five-fold repetitions of §34.24, most of it phylo.io loads running to their budgets
(`endurance_extra` alone 10 h 36 min, `ceiling` 5 h 13 min). `RERUN_REPORT.md` holds the claims and
the table-by-table figures, `RERUN_LEDGER.md` every changed median against v0.2.1.

**Five runs changed little that one run had said.** Almost every repeated cell has an interquartile
range under 1%: phylo.io paints in 8.7 s [8.7–8.7] at 17,645, compares in 198 s [198–199] at 10,000;
PhyloDelta loads in 0.21 s at every size; builds at 564,640 take 245.1 s [244.6–245.3]. Outcomes did
not split either: where phylo.io failed in one load it failed in all five, the same way, with one
exception — at 564,640 under the 30-minute budget the renderer crashed in one load of five and was
still working at the limit in four. The repetition earned its cost by removing the possibility, not
by moving the numbers.

**What it did find:**

* **The jump** (§34.14, corrected in *Corrections*). Sampled across sizes, phylo.io's "Highlight BCN"
  works on 160 of 160 clades whose best corresponding node is not the other tree's root, and throws
  on 229 of 229 attempts on those whose counterpart is; the dedicated probe, 120 of 120 each way. How
  many clades have the root as counterpart varies by load (22, 22, 1, 22, 22 at 1,000), since the
  comparison is not deterministic (§34.4).
* **Phylo.io cannot re-root a compared tree** (Table 24). `trigger_("reroot", …)`, the call its own
  context menu makes, throws in compare mode, in two ways: at 1,000 leaves while redrawing
  (`Viewer.color_edge`: `colorScale.node is not a function`), and from 2,500 when
  `compute_topology_and_render_bounded_viewer(true)` restarts the comparison and
  `compute_visible_topology_similarity` posts the re-rooted model to its worker (`Maximum call stack
  size exceeded`). Checked by hand at 1,000 and 2,500: outside compare mode the same call on the same
  clade works. The comparison is never recomputed, so Table 24 has no phylo.io time to set beside
  PhyloDelta's — the one interaction that makes both tools redo the expensive half is the one
  phylo.io does not complete. Recorded as a finding about the tool, like the jump, and not worked
  around: re-rooting before comparing would time a different action from the one a user takes.
* **PhyloDelta re-roots in a build plus 2–5 s** (§56): 250.1 s [250.06–250.11] at 564,640 against a
  245.1 s build. Below 35,290 the worker's 2 s poll sets the time (0.7–2.7 s at 2,500), not the tree.
* **Memory under a 30-minute budget** (Table 4), now for both tools: phylo.io's renderer peaks at 3.5,
  6.1, 9.5 and up to 11.8 GB at 17,645, 35,290, 70,580 and 564,640, and finishes no comparison;
  PhyloDelta's stays at 199–226 MB at every size.
* **First opening** (Table 1): precompute plus load is 2.3 s to 10,000 leaves and 245.3 s at 564,640.
  It is the figure for the first person to open a comparison; every later opening is the 0.21 s load.

**Fixed after the run, changing no number** (the CSVs before and after are byte-identical): Table 15's
note read "the eight largest, 922 to 997 leaves" as fixed text, and now reads its counts from the
loads; Table 24 gained its note on phylo.io's two errors; and Table 13 said phylo.io's re-root
recomputes the comparison, which this run showed it does not. `rerun_ledger.py` learnt the renamed
headings, per table and for the old file only, and compares medians, so a cell that only gained an
interquartile range is not listed as changed.

## 35. The frontend holds what it has already seen

The library shipped a two-tier LRU — `CacheManager`, with warm and rendered queues, an eviction
callback, and in-flight deduplication — exported it from its public API, and **nothing ever
constructed one**. The only `new CacheManager` calls in the repository were in its own test file.
Every navigation went to the network, including pressing Back onto a view that had been on screen a
moment earlier.

Recorded as its own section because it was found by being asked a direct question about it, and
because the first answer given was wrong twice over: first that no such cache existed (a `grep`
whose `--include=*.ts` the shell had expanded and failed on, read as "no matches"), then that the
only caches were the server's. Neither the frontend nor the library was searched properly until the
question was asked a second time.

### 35.1 What it is keyed by, and what it is not

The key is the request: tree, root, budget, comparison, metric, and `keep`. Nothing else, and in
particular **not `labelClades`** — that option changes the names the viewer draws without changing
the response, so the cached value is the server's slice and the viewer's tree is rebuilt from it on
every application. Keying on it would discard a good response every time the option was toggled.

The tree id is percent-encoded before being joined with `|`. A tree id is user-supplied, and two
different requests colliding on one key serves the wrong tree — a far worse failure than a miss.

### 35.2 The bound is a constant, because the claim is

2 MiB, and the reasoning is the thesis claim rather than a round number. The frontend sits at **3.6
MB flat from 1,000 to 564,640 leaves**; a cache that grew with the tree would hand back exactly what
the design bought. A slice is 5.3–6.7 KiB at every size, so 2 MiB holds roughly 300 of them against
the tens a session visits — the bound is what guarantees the claim, not something a user meets.

Entries are charged by an estimate, not measured: four numeric columns and a boolean at one entry
per node, plus two bytes a character for labels and eight for each comparison column. What the
estimate must not be is *constant* — an expanded slice and a collapsed one differ by an order of
magnitude, and charging them alike would let a handful of expanded slices sit inside a budget that
believed itself nearly empty.

A slice larger than the whole budget is **not cached**, and the library throwing `RangeError` rather
than evicting everything for one entry is the right call — but "expand all" on a 5,000-leaf tree can
legitimately produce such a slice, and refusing to *display* it because it will not fit in a cache
would be absurd. The view is unaffected; the next visit pays again.

### 35.3 The rendered tier maps onto the two panels

At most two entries are ever protected from eviction: the slice each panel is currently drawing.
That is what the two-queue design is for, and it is why eviction stays O(1) — the warm list's tail
is popped without scanning past the protected entries. A panel that unmounts releases its entry;
without that, switching from comparison to comparison would fill the budget with views nobody is
looking at.

### 35.4 Two things that had to be got right rather than assumed

* **Reload must still mean reload.** Bumping the effect's nonce alone now re-runs it straight into a
  cache hit and changes nothing on screen — a reload button that visibly does nothing, which is
  worse than not having one. A tree id outlives the bytes behind it (a rebuilt store keeps the id),
  so reload discards what is held for that tree first.
* **`registerPending` is deliberately unused.** It exists to stop two callers fetching one key twice,
  and `useSide` already solves that more precisely with an `AbortController` and a sequence number.
  Sharing one promise between panels would let either panel's abort reject the other's request —
  trading a duplicate 5.9 KiB fetch for a cross-panel failure.

### 35.5 `phylo-tree-viewer/performance` is a separate entry point

Importing the cache from the package root pulls in Sigma, which needs a WebGL context: three web
test suites failed on `WebGL2RenderingContext is not defined` the moment the frontend imported it.
The split is the honest statement of the dependency — this code is domain-blind *and* renderer-blind,
and the export map now says so.

`CacheManager.keys()` was added at the same time, so a caller can invalidate one tree's entries
without keeping a parallel index of what it inserted. That index is the thing to avoid: eviction
happens without the caller asking, so the copy goes stale silently.

### 35.6 What it bought, measured

Less than expected, and the measurement is the point. §34.14 has the figures: on a cache hit the
network cost of a navigation goes to **0 ms**, confirming it works — and the navigation still takes
the same total time, because the round trip was never the cost. About 42 ms of a ~49 ms navigation is
building the tree and drawing it.

So this is not a performance improvement; it is the removal of a needless request, and a measured
answer to "how much of navigation is the server". The headline figures in §34 were all taken
**without** any caching, which makes them a floor rather than a best case.


---

## 36. A metric that fails is named, and does not fail the comparison

Found by measuring §34.15, not by reading: asking for three metrics and getting two back looked
exactly like asking for two.

### 36.1 Why a failing metric must not fail the comparison

The pipeline's existing behaviour — log the refusal, carry on — is right, and the fix does not change
it. Correspondence is the O(n²) step and is **shared by every metric** (§9); it is 256 s at 564,640
leaves. Refusing the whole upload because one of three metrics could not run would discard all of
that to deliver nothing, when what was actually produced is a complete, usable comparison missing one
column. So the comparison stays `ready` and `error` stays null: `error` means *the comparison* failed,
and overloading it would make a partial success unreportable.

### 36.2 What was wrong was the silence

Absent data must look absent (a rule this project already had, and this broke). A metric missing from
a ready comparison carried no statement about itself. Three places now do:

* **`comparisons.metric_errors`** — JSON `{name: reason}` on the row, written on every `finish`, so a
  retry that succeeds clears a previous attempt's failure rather than leaving it attached to a
  comparison that now has the metric.
* **`GET /comparisons/{id}/status`** — gains `metrics_ready` and `metrics_failed`. `metrics` keeps
  meaning *what was asked for*: it is the record of the request and must not be quietly rewritten to
  whatever succeeded, or the question "did I get what I asked for?" becomes unanswerable.
* **The upload panel** — says so while the uploader is still looking at it, styled `--warn` and not
  `--danger`, because the result is usable and colouring it like a failure would say the upload did
  not work when it did.

`metrics_ready` is read from the **store**, not from the row: `registry_pairs.available(pair_id)`, the
same source the datasets listing and the slicing routes answer from. A second source of truth here
would let a client be told a metric is ready and then refused it.

### 36.3 JSON in a column, not a metric_results table

There are one or two of these per comparison, nothing queries across them, and a table would add a
join and a second place for the two to disagree — the same argument that kept the job state on the
comparison row rather than in a jobs table (§24). The read is guarded rather than trusted: a status
poll must not 500 because a row predates the column, so a malformed value reports as no failures.

### 36.4 Verified against a binary that fails the way the real one does

The interesting failure mode is not a missing executable, it is **silence**: TreeDiff's binaries exit
0 with empty stdout on input they cannot take. A stub doing exactly that, in place of `trip_sht`, with
the real `rf_postorder` beside it, produced the intended outcome end to end — `ready`, `error: null`,
`metrics_ready: [rf, rf-treediff]`, and `triplet` named with the pattern it failed to match. The
manifest's `required: true` is what converts that silence into a refusal; without it the metric would
have written an empty result that looked computed.

Each assertion was checked against the behaviour removed: dropping the route's reporting fails the
naming test, and dropping the worker's recording fails that one and the retry test.

### 36.5 What this does not do

The comparison *view* does not repeat it. A user returning a week later sees a metric selector with
one fewer option and no explanation on screen — the reason is available from `/status`, but nothing
fetches it there. Recorded rather than done, because the uploader at the moment of upload is who was
actually uninformed.

## 37. Finding a node by name, in both trees

Asked for in review: a way to type a name and find it in both trees. In these trees the name a panel
draws beside a leaf **is** the sequence type. The labels are bare numbers (`6765`, `9102`), 16,959 of
vibrio-nj's 17,645 appear in the `ST` column of `vibrio.tsv`, and `fromSlice.ts` draws the label
unchanged. So "search by ST" and "search by label" are the same feature, and typing what is on
screen is what must work.

### 37.1 The server answers, because the client cannot

A panel holds its tree as one slice, 50 to 200 nodes. A name behind a wedge is not in it, and
sending every label so the client could search would be the whole-tree download the thesis argues
against. `GET /trees/{id}/search?q=&limit=` is per tree and returns stored node ids. Those are what
the existing jump already takes (`/ancestor`, then a slice with `keep`, §27.4 and §33), so finding a
node and going to it is the menu's "find this leaf in the other tree" with a different source for
the id.

### 37.2 What matches

* **Every node with a real label, not only leaves.** Leaves-only was the first proposal. It was
  changed because goeBURST puts STs on internal nodes (`((9080,24265)8808, …`), and leaves-only would
  answer "not in this tree" for an ST that is there. goeBURST is out of scope (§1.8), and none of the
  three served trees names an internal node once stored. vibrio-nj's file names its root `211`, but
  suppressing the unary root drops it. So today this only matters for uploads. `""` and `_` are not
  names and never match, the same set the client blanks.
* **Exact, then "starts with".** Exact comes first so the leaf read on screen leads the list. Prefix
  matches are ordered shortest first, then alphabetically, which puts numeric STs in numeric order
  without parsing them. "Contains" was left out: for numbers it is mostly noise (`1203` inside
  `11203`, `51203`).
* **Case-insensitive.** It makes no difference for digits. For an uploaded tree with names, not
  finding `VC_` when typing `vc_` would be a miss nobody could explain.
* **No match is a 200 with `total: 0`, not a 404.** The tree exists and was searched, and for a
  comparison "not in this tree" is the useful answer. An empty query is refused by name
  (`empty_query`). Answering it with nothing would be a claim about the tree made from a question
  that asked nothing.

### 37.3 Both trees, merged by label

Each tree is searched on its own, and the client merges the two answers into one list keyed by label,
with ✓ or ✗ per side. A name in one tree only is therefore visible *before* it is picked. Searching
one tree and following the correspondence would save one bisection (microseconds). But it ties search
to a pair, makes the two directions asymmetric, and needs a second lookup anyway to say a name is
absent.

On picking a row:

* **Each panel that has the name jumps to it**, through `focusWithContext`, the same path as the
  menu.
* **A panel that does not have it stays exactly where it was** and says so *inside itself*
  ("211 is not in vibrio nj. This panel has not moved."). This is not the modal `Notice`, because the
  other panel just moved, and a dialog over both would hide the half of the answer that was found.
* **A side whose request failed reads `?`, never ✗**, and its message says it could not be searched.
  "Not in this tree" is a claim about the data, and a failed request supports no claim.
* **Both panels keep their mark** when the name was found in both. Otherwise one mark across both
  panels still holds (§33). Marking a found-in-both name in one panel only would hide half the
  answer.

### 37.4 A race the search exposed in the mark

Driving consecutive searches in a browser marked the wrong node. The chip read `Found: 14971` (a node
id), and the highlight sat on the previous search's leaf. `markAt` was `keep === null ? null :
slice.kept`. A jump sets `keep` at once, but the slice that honours it arrives later, so for one render
the *new* target was paired with the *old* slice's `kept`. The view marked that node, recorded the
arrival as done, and never corrected it. The menu jump had the same race whenever the target panel
already held a mark. The search just makes that the common case.

`useSide` now records the `keep` the slice on screen was asked with, and reports `markAt` only when
it matches the current one. A test holds the second slice back and asserts `markAt` stays null in
that window. It fails without the change, with `expected { node: 11 } to be null`.

### 37.5 What it costs, measured

The index is two sorted Python lists (keys and node ids), built on a tree's first search and held
for the life of the process, like the readers beside it. A numpy string array was not used because
its fixed width is the longest label, so one long name in an upload would size every entry. Measured
under `tracemalloc`, which slows the build, so the build times are upper bounds:

| Tree | Named nodes | Build | Heap | Exact lookup | `1` (widest prefix) |
|---|---|---|---|---|---|
| vibrio-upgma | 17,646 | 30 ms | 1.7 MB | ~2 µs | 0.8 ms |
| clostridium-upgma | 27,962 | 48 ms | 2.7 MB | ~2 µs | 1.0 ms |
| synthetic, 500,000 | 500,000 | 684 ms | 45.8 MB | ~6 µs | 9.6 ms |

The build excludes decoding the labels from the store's memory map, which was not measured
separately. The first search of a large tree pays both, once. After that, a search is dominated by
the two jumps it triggers, each an `/ancestor` call plus a slice, about 2 ms of server time (§33).

### 37.6 What this does not do

* **Across species, an ST number is not an isolate.** clostridium-upgma and vibrio-upgma both have a
  leaf `1203`, and the search marks both. The pair already reports `same_species: false` and
  compares by shared labels on that basis. The search inherits that and adds nothing to it.
* **The other panel's pin outlives its chip.** When a jump lands in one panel, the other panel's
  highlight and chip are cleared, but its `keep` is not. This predates the search: the menu jump does
  it too. The panel goes on holding a leaf out of a wedge with nothing on screen saying why. That is
  exactly what §33 removed for the header's ×. Not changed here, because clearing it re-slices the
  panel the user did not act on.
* **A rebuilt store under the same tree id** keeps serving the old index until restart, as the tree
  readers already do.

### 37.7 The mark follows the leaf when the view changes

Reported after the search shipped, and reproduced in a browser for both ways of arriving. The
behaviour was identical, and wrong for both. Jump to a leaf and go back. The slice correctly reported
the leaf behind wedge 15304 (`kept: {node: 15304, exact: false}`), but the wedge was not marked and
the chip still said "Found: 1203". The mark effect flashed an arrival once and then returned early on
every later slice, so `exact: false` was only acted on when the *first* landing was already behind a
wedge. §33's promise ("going back must not drop it") held for `keep` and not for what the user sees.

Now every new slice re-places the mark on whatever stands for the leaf, and the chip switches between
"Found" and "Found inside … (in this clade)" as the view moves. The move is **steady, not flashed**:
`highlightByNode(id, { flash: false })`, added to the library for this. Blinking on every step back
would announce an arrival that did not happen, which is the replay the flash-once rule was written
to stop. A panel whose mark was taken by a jump into the other one is not re-marked: it still holds
the pin (§37.6), but showing it again would put two marks on screen.

The slice's `kept` now carries the requested node's `label`. A leaf that arrives already behind a
wedge is not in the tree built from the slice, so the chip had only its id to show ("Found inside:
15544").

**The wedge carries the mark, not a ball beside it.** Once the mark landed on a wedge it still
showed as the generic highlight: an enlarged magenta circle next to a black triangle. The clade
presenter hides a collapsed clade's marker, but the comparison operator's highlight runs after it in
the reducer chain and painted that marker back. The library now lets the comparison operator hand
the mark to whoever draws a node (`drawMarkWith`), and `createComparison` wires it to the clade
presenter. The triangle turns magenta, blinking on arrival like any mark, and the marker stays
hidden. The tests attach the presenter first, as `createComparison` does, which is the order that
produced the ball. Both fail without the hook.

### 37.8 One message for a jump that could not land, in the panel, and fading

The search said "211 is not in vibrio nj" inside the panel that did not move. The menu's "find this
leaf in the other tree" said the same thing in a modal dialog over both panels, in different words.
Both now go through the panel's own `jumpError` and read the same sentence (`absentFrom`): "*label*
is not in *tree*. This panel has not moved." That includes a search whose request failed, which used
its own state. The modal is gone from the comparison view.

**"Not in this tree" fades after six seconds**, with a short fade-out at the end. It is an answer,
read once, and left up it covers a panel the user has gone back to working in. **A failed request
does not fade.** "Could not work out where that leaf sits" stays until dismissed: an error that
vanished while the user was looking at the other panel would be an error they never saw. A jump that
lands clears an earlier message in that panel, because the message was about a question the jump has
just answered.

Checked in a browser on ST 211: the message is there at 1.5 s and 5 s, gone at 7 s, with no modal.

### 37.9 A search flashes in both panels

A search that found a name in both trees flashed it in only one panel, and searching the same name
again flashed neither. The mark effect runs for both panels whenever either panel's slice changes.
When the second panel's slice arrived, the effect re-placed the first panel's mark steadily
(§37.7's quiet move) and so stopped the blink still running from its own arrival. A repeated search
was not a new arrival at all.

The decision is now a tested function, `markAction(prior, arrival, slice)`: *flash* a new arrival,
*move* quietly only when **this** panel's own slice changed, otherwise *keep* and leave it alone.
A search pick also asks each panel it moves to flash the searched node when it arrives, even one
already marked, and only that node. The panel's previous mark, still on screen until the new slice
lands, does not flash on the way out. The menu's jump is unchanged: it flashes once in the panel it
lands in.

Measured by counting magenta pixels per panel in screenshots every ~100 ms for 3 s after the search
(on/off changes, left/right):

| | First search for 1203 | Same name again |
|---|---|---|
| Before | 10 / **0** | **0 / 0** |
| After | 10 / 10 | 10 / 10 |

### 37.10 A mark is re-placed by stored id after every redraw, or removed

Reported from use: after a jump, going back showed the leaf "inside" a clade, but expanding the
clades never reached it; and after collapse all, expanding the marked wedge put a magenta ball on an
unrelated internal node.

**The server was right.** `kept` was checked over 9,000 cases (150 leaves per tree × five ancestor
roots × budgets 2, 5, 50, 200): the named node was in the slice, contained the leaf, and was the leaf
or a wedge every time. **The fault was the highlight.** The library holds it by graph id, and every
redraw hands graph ids out again. Expanding a clade (`focus`) dropped the pin, by the §33 rule that a
focused clade may not contain the node, but nobody removed the highlight. It stayed on `n1`, which
after the redraw was node 17202, unrelated, while the chip went on saying "Found inside: 1203". From
there the leaf was no longer pinned, so no amount of expanding reached it.

* **Focusing keeps the pin.** Whether a clade contains the node is not the client's to guess: the
  server ignores a `keep` outside the requested root and answers `kept: null`. Inside, the leaf stays
  drawn and marked; outside, `SideState.markOffView` is true and the chip says "(outside this view)"
  with nothing lit. Going back re-places it.
* **The one rule:** after any redraw the highlight is re-placed by stored id or removed, never left
  where it was. The re-place is keyed on the drawn *tree*, not the slice, because switching clade-size
  labels rebuilds the tree without a new slice and reassigns graph ids all the same.
* **A jump that takes the mark from the other panel takes it whole**: highlight, chip *and* pin,
  as its × would. This closes the §37.6 caveat. The pin left behind kept reshaping a panel around a
  leaf nothing on screen mentioned. The search's found-in-both case still marks both panels.

`code/bench/harness/check_marks.mjs` holds this as a check: a seeded random walk over both panels
(jump, search, back, reset, expand a wedge, the marked one half the time, expand all, collapse all,
clear) that asserts after every step that the lit node is the one the slice names, or nothing when
nothing should be, and that the chip agrees. The lit node is read back through
`ComparisonOperator.getHighlightedNode()`, added for this, and resolved in the drawing on screen. On
the code before the fix it broke the invariant from step 17. After it, two seeds of 250 steps each
pass. It allows a settled view up to ~1.6 s: expand all on vibrio draws a 35,289-node tree, and the
chip trails the highlight by a few hundred milliseconds behind a render that size.

## 38. Rebuilding a deployed store

Found deploying §37 to the university server. Every comparison answered 500, and the fix suggested
for that then put seven comparisons nobody asked for on the home page. Three defects, all fixed:

* **A stale metric result was a 500.** The version guard from the RF convention change (§34.19)
  refused a result computed by the older `rf` correctly, but as a bare `ValueError`. The message
  naming the fix reached only the server log. It is now `MetricVersionMismatch`, and one handler
  turns it into **409 `metric_version_mismatch`** wherever a pair is opened, so no route can let it
  out as a 500. Its hint names `compute-pairs --only <pair>`, not `build-all`: the deployment seeds
  with `build-all --if-empty`, which on a populated volume does nothing. That is also why the stale
  results were there.
* **The sweep paired uploads.** `compute-pairs` took every tree in the store, so on a deployment it
  paired two users' uploads with the demo trees and with each other. It now sweeps only the trees
  `datasets/gen_trees` names. `--only` may still name any pair, which is how a stale upload is
  rebuilt.
* **The sweep took over what it touched.** `record_computed_pair` overwrote the owner of an existing
  row with the sweep's. In demo mode everyone is that owner, so nothing showed. Under real logins it
  would have moved an upload out of its uploader's list. An existing row now keeps its owner.

Each has a test that fails without its fix: the sweep test (an "upload" under `fd53852fb949`
appeared in the pairs), the ownership test (`[] == ['a__b']`), and the API test (500 for both URLs
the page requests).


## 39. Nothing on screen may resize the page

Reported from a Windows machine, twice. First, switching the typing data on made the whole app
tremble. A dependency-list bug was fixed then (CLAUDE.md, open threads), but it was not the whole
cause. Later, zooming made the app tremble, and only zooming the **right** panel. Neither happens on
a Mac.

### 39.1 What it was, measured

Frames pulled from both recordings showed the window gaining a vertical *and* a horizontal scrollbar
on one frame and losing both on the next, with the panels jumping each time. In the app, the page was
consistently **1px wider than the window** (`scrollWidth` 1281 against `clientWidth` 1280), and
every element sticking out was one of Sigma's canvases in the right panel:

* The two panels share the window with a 1px gap: at 1280px each is (1280 − 1) / 2 = **639.5px**.
* Sigma sizes its canvases in whole pixels, so they were **640px**. The right panel's canvases ended
  at x = 1280.5, half a pixel past the window. The left panel's half pixel lands in the gap, inside
  the page, which is why only the right panel set it off.
* On Windows a scrollbar takes about 17px. Half a pixel of overflow brought one in, the narrower
  window made the panel width whole, the canvases fitted, the scrollbar left, the width went back,
  and so on every frame. Anything that makes Sigma re-measure re-armed it: a zoom (each render
  re-measures) or the typing footer appearing (a fractional height).
* At **1281px** nothing happened: (1281 − 1) / 2 = 640 is whole. It depends on whether the window
  width is odd or even, which is part of why it looked intermittent.

### 39.2 Two independent guards

* **Panels clip** (`.panel { overflow: hidden }`). Nothing drawn in a panel — canvases, tooltips,
  wedges, the in-panel message — can make the page larger.
* **The page never scrolls** (`html, body { overflow: hidden }`, the app at `height: 100%`). The app
  is one window-sized layout, and everything that can grow already scrolls in its own box (the
  chooser, menus, legends). A page scrollbar added nothing and was the thing that took the space.
  Checked: in a 320px-tall window the chooser still scrolls and the page does not.

Each was measured on its own with the other overridden, and each stops the loop alone. Two are kept
so that a future change to one is not hidden by the other.

The comparison tooltip was a third route. It was placed 8px from the node with no check against the
edge, so hovering near the right panel's edge pushed it past the window. `placeInside` now flips it
to the other side of the node at an edge and pins it when neither side fits.

### 39.3 Reproducing Windows on a Mac

macOS scrollbars float over content and take no space, so the loop cannot happen while developing
on one. Playwright's headless Chrome is the same by default, because it also passes
`--hide-scrollbars`. Measured on a scrolling div: 0px with the defaults, **15px** with
`--hide-scrollbars` dropped and `--disable-features=OverlayScrollbar`. Under those two settings,
zooming the right panel flipped the layout **86 times in ~2.5 s** at 1280px. After the fix it flipped
0 times at every width tried.

`code/bench/harness/check_layout_stability.mjs` keeps that as a check. It runs typing on, zooming
each panel, hovering the right edge and settling after window resizes, at even and odd widths, and
fails on any flip or any frame with a page scrollbar. It refuses to run, rather than pass, if
scrollbars take no space. Against the code before the fix it reports 11 unstable cases.

## 40. Fewer round trips per navigation

Asked from use: on an unstable connection, navigating waits on requests for views that differ from
what is already held only in which leaf is pinned. Measured before anything was changed, with
`code/bench/harness/measure_requests.mjs`: the `check_marks` walk (seed 11, 250 steps, both panels),
recording every API request per step, with Chrome emulating no added latency and then 300 ms per
round trip.

### 40.1 What the requests were

* **The pin was not the main cost.** Of 141 pinned slice requests, 19 (13%) could have been answered
  from responses already held: 12 because the pin did not matter (`kept: null`), 7 because the
  unpinned view already drew the leaf. Most pinned views really differ, because the pin pulls the
  leaf out of a wedge.
* **The round trips were.** A jump was `/ancestor` and then the slice, two in sequence, a median
  672 ms at 300 ms per round trip. A search added a third in front, 1,513 ms.
* **Removing a pin re-fetched the view.** 37 of the 213 slice requests did only that: clearing a
  mark, or the other panel losing its mark to a jump (§37.10).
* A cache per panel was considered and measured out. Keys include the tree id and the panels always
  show different trees, so no extra hit is possible; the cache held 7 slices in 42 KB of its 2 MiB
  with no evictions. The one slice it never holds is "expand all" on a large tree, which is larger
  than the whole budget and is refused rather than allowed to evict everything else.

### 40.2 What changed

* **Removing a pin keeps the picture.** The pinned slice on screen is still a true summary of that
  root at that budget, so only later navigation goes unpinned. It does not apply when the pinned
  request was still in flight, which the change aborted; that one is replaced.
* **A jump is one request.** `/slice?around=<node>&min_leaves=` climbs to the same ancestor as
  `/ancestor` (one shared `climb`) and returns that slice with the node kept, the chosen root in
  `root`. A test asserts it equals the two-request answer exactly. `around` with `root` or `keep` is
  refused by name. The client puts the response in the cache under exactly the request the panel
  then makes, so the panel finds it there.
* **Prefetching the views "back" would show** was built, measured (back from 345 ms to ~3 ms), and
  **withdrawn**: it doubled the requests (each jump fetched up to three views whether or not the
  user went back), and the simpler design was preferred.

| seed 11, 250 steps | before | after |
|---|---|---|
| requests | 335 | **214** |
| slice requests | 213 | **182** |
| jump: requests / median wait at 300 ms | 2.48 / 672 ms | **1.00 / 351 ms** |
| search: requests / median wait at 300 ms | 6.00 / 1,513 ms | **4.00 / 1,207 ms** |
| back: median wait at 300 ms | 341 ms | 340 ms |
| clear mark: requests per step | 0.47 | **0** |

### 40.3 Found while measuring

* **A jump into one panel while the other held a mark silently lost its mark.** The mark effect
  goes over both panels in one pass. The jump's panel took the mark from the other, and the other was
  then processed with state from *before* that take, read as a fresh arrival, took the mark back and
  cleared the jump's. The view moved; neither panel was marked. 7 of 58 jumps in the walk. A panel
  whose mark the pass has taken is now not looked at again in that pass. `check_marks` could not see
  it, because "nothing marked anywhere" is consistent. It now also asserts that every jump and search
  *takes*: the panel ends holding the target or says why it could not. Without the fix it reports the
  7; with it, none over two seeds of 250 steps.
* **The benchmark seam vanished mid-walk.** `window.__phylodelta` was deleted and re-created on every
  render, and React 19 can run that cleanup and setup in separate tasks during a heavy render. A
  runner polling every 20 ms found it missing. It is now installed once, on mount, and reads the live
  actions through a ref. The navigation benchmark's `__step` polls the same seam.

## 41. The demo is vibrio and clostridium, by name

`datasets/gen_trees` is both the demo's source and the obvious place to drop a generated tree. Until
now anything matching `<species>-<upgma|nj>-tree.nwk` there was loaded and compared with every
other demo tree. A *Staphylococcus* tree put there would have joined the home page paired with
vibrio and clostridium, matching sequence-type numbers that mean nothing across species. A deployed
store had already shown such a pair at 10,659 "shared" leaves.

The demo species are now named: `config.DEMO_SPECIES`, default `vibrio,clostridium`, overridable with
`PHYLODELTA_DEMO_SPECIES`. A tree of another species in the folder is left out of the build *and of
the comparison sweep* (both go through `catalogue.discover_tree_sources`), and `ingest-trees` names
each one it skipped and why. Other trees are compared the way any user compares trees, by uploading
them. Built from the real folder with a `staphylococcus-nj` tree in it, the store holds exactly
`clostridium-upgma`, `vibrio-nj` and `vibrio-upgma`.

## 42. A metric says where its implementation comes from

Asked for in review: where a metric is offered, cite the paper behind it. Each `metric.json` carries
one `reference`, `{citation, doi}`, for **where the implementation comes from**, and `/metrics`
serves it with a resolved `https://doi.org/…` link. The upload panel shows it under the chosen
metric as "Computed as in …", and nothing else. The first sentence of the metric's description used
to sit above it, and mostly repeated it. The description stays in the manifest and in `/metrics`,
where it records why the metric exists and what its numbers mean.

* **Only the implementation.** A first version listed two references per metric, the paper that
  defines the metric and the one that computes it, each with a `role`. Review feedback was that this
  was more than a user choosing a metric needs: what they want to know is whose computation they get.
  The defining papers (Robinson & Foulds 1981 for RF, `10.1016/0025-5564(81)90043-2`; Critchlow,
  Pearl & Qian 1996 for the triplet distance, `10.1093/sysbio/45.3.323`) are recorded here and in
  *References and provenance*, not in the manifests.
* **Checked at load, refused by name.** A reference with no citation, or a DOI that is not
  `10.xxxx/…`, stops the metric loading with the metric's name in the error. A manifest still using
  the earlier `references` list is refused, not ignored, since ignoring it would drop the citation
  silently. A test requires every shipped metric to name its implementation, with a DOI.
* **The DOI was checked against Crossref** before it was written down: Branco, Vaz & Francisco 2024
  (`10.3390/a17010015`; Crossref dates it to its online publication in 2023, in volume 17, which is
  2024).

* **Software without a paper is cited as software.** `triplet` first cited Branco, Vaz & Francisco
  too, because TreeDiff computes it. Spotted in review: that paper is about Robinson-Foulds only (its
  abstract and references never mention triplets), TreeDiff's README names no paper for its triplet
  programs, and Crossref lists none by those authors. So `triplet` cites TreeDiff's `trip_sht` by its
  repository link, and a reference may give a `url` instead of a `doi` (never both; `https://` only).
  Brodal et al. (2013) may well be the algorithm behind it, but that is a guess, and a citation that
  cannot be backed is worse than none. A test asserts `triplet` is not credited to the RF paper.

The two RF metrics cite Branco, Vaz & Francisco differently. `rf-treediff` because TreeDiff is that
paper's program. The built-in `rf` reads "PhyloDelta's own implementation, following the method of …".
It is this project's Python code, which follows the paper's way of preparing trees (§1.10) but not its
code, and citing the paper alone read as if TreeDiff computed it (review feedback).

## 43. A typing category's colour can be chosen

Asked for in review: let the user change the legend and bar-chart colours. Chosen **per category**
(over a choice of whole palettes): click a legend swatch, pick a colour, and that category is drawn
in it in both panels; "Reset colours" gives every category back its palette colour.

* **In the library, a choice is an override, not a reassignment.** `CategoricalColorScale` gains
  `setColor` / `clearColor` / `clearColors`. A chosen key still takes its palette slot, so the keys
  after it keep their colours and clearing the choice gives it back exactly the colour it would
  have had. That holds even when the choice arrives from a link before the key was ever drawn.
* **In the URL**, like the other view options: `cc=<hex>.<category>`, colour first because a
  category name is arbitrary text and may contain the separator. An entry that is not six hex digits
  and a name is dropped. So a refresh, a shared link and the exported report (which reads the scale)
  all show the chosen colours.
* **Applied when committed, not while dragging.** A colour input's `input` event fires on every step
  of a drag, and each would redraw both panels' bars and rewrite the URL, so the swatch listens for
  the native `change` event. The view depends on a string key of the choices, not on the options
  object, which is new on every navigation. Redrawing on identity is the bug `useTypingData` has
  had three times.

Checked in a browser: choosing black for a category turned its swatch and 16 bar segments black,
wrote it to the link, survived a reload, and reset cleanly. The layout check still passes.

## 44. Branch lengths: written beside the branches, and a log scale

Asked for in review: show each branch's length, and let the lengths be drawn on a linear or a
logarithmic scale.

**Written beside the branches, in both layouts.** A View options switch ("Branch lengths", `bl=1` in
the URL) turns on a new library presenter, `BranchLengthPresenter`. It writes each branch's length on
its horizontal stretch, formatted to at most three decimals with trailing zeros dropped (0.5, 1.235,
12). A length that would round to zero reads "<0.001", not "0", which would claim the branch has no
length.

* **Only where it fits.** A slice can hold 600 tips. A label is drawn only when its branch is drawn
  wider than the text, and not over a label already placed: where rows sit closer than a line, the
  second of a pair is left out. Zooming in reveals more. Measured on vibrio-upgma: in a linear
  phylogram a few branches of ~500 leave room for a handful of labels, and zooming in brings out the
  short internal ones (0.36, 0.38, …).
* **Decided per frame, on the presenter's own canvas.** Visibility depends on screen width, which
  changes with the camera, and the graph's reducers run when the graph is processed, not when the
  camera moves. Sigma's built-in edge labels were not usable: Sigma draws an edge's label only when
  both extremities' labels are visible, and a branch here runs between invisible connector points.
* **The real length.** The layout puts `branchLength` on the edge that draws each branch: unclamped
  and unscaled, and never on a phylogram's leader. A log-scaled phylogram still says how long a branch
  really is.

**Log scale.** `LengthScale` (`linear` | `log`, `ls=log` in the URL) is offered in View options only
for a phylogram, since a cladogram ignores lengths. On the log scale each branch is drawn as
`log(1 + length)` and positions are still the sum along the path, so the topology is unchanged.
`log1p`, not `log`, because it is defined at 0 and nearly linear for short branches; negative NJ
lengths keep their sign. On vibrio-upgma, where a few branches of ~500 flatten everything in a
linear phylogram, the log scale spreads the tree out and makes most lengths readable.

Checked in a browser in both layouts and both scales. The layout and mark checks still pass.

---

## 45. The static-file demo is retired, and the guides move to `docs/`

**Decision.** `code/lib_demo`, the original demo that loaded whole trees from static files, is
removed (2026-10-15). The design record moves to `docs/DECISIONS.md`, beside the user and
integration guides written for handing the project over to PHYLOViZ.

**Rationale.** `lib_demo` existed to prove the library works without a server (§28). The web app
now proves the same boundary every day, consuming the library by package name with data from an API
it fetches itself, so the library still never fetches. Keeping a second, frozen consumer cost a
workspace member, a Docker build line, a CI step and a set of probes that could no longer run
(`bench/harness/real_tree_probe.mjs`, `probe2.mjs`, `smoke_demo.mjs` drove it; they are removed with
it). Its measurements stay recorded where they were made, including the comparison against phylo.io
listed under Corrections. Earlier sections that name `lib_demo` describe the project as it was then.

---

## 46. Moved leaves: the maximum agreement subtree, computed here

**Decision.** A metric `mast` reports the **maximum agreement subtree**: the largest set of leaves
both trees arrange identically. Every other shared leaf has *moved*. It is PhyloDelta's own
implementation, in C++ with a Python reference (`metrics/plugins/mast`, `native/src/mast.hpp`),
following Steel & Warnow (1993). Per node it stores **how many of its leaves moved** (`moved`,
float32; a leaf 1 or 0, NaN outside the compared pair), which is what the web view colours and
what lets a collapsed clade say how many of its leaves moved. It declines, by name, a pair whose
table would not fit the deployment's memory budget (§50; it was a fixed 40,000 leaves until then),
and the demo catalogue is built with it.

**Why it exists.** The supervisor's R script (`examples/04_trees_spr_metrics_and_trace.R`) computes
a "trace" of differing leaves with `phangorn::mast`. Every other metric here answers *how
different*; this one answers *which leaves*, which is the list a biologist acts on.

**Alternatives considered.**

* **Run phangorn in R, as the script does.** Measured on the ladder subsamples of the real pair,
  `mast` alone: 0.8 s / 323 MB at 1,000 leaves, 5.1 s / 565 MB at 2,500, 25 s / 1.4 GB at 5,000,
  188 s / 4.9 GB at 10,000 — and at the demo pair's 17,645 it **crashed after 47 minutes** at 8 GB
  with `subscript out of bounds` in `mast.fit`. It keeps a vector of labels for every pair of
  nodes. Rejected as the implementation; kept as the test oracle (`tools/mast_phangorn.R`).
* **Also an SPR distance** (`phangorn::SPR.dist`, which the script computes beside it). Not needed
  for MAST — `mast` and `mast.fit` never call it; in the script its result only fills a column —
  and as a distance it adds a fourth number beside RF, triplet and RF-TreeDiff. Exact SPR is
  NP-hard; phangorn's estimate took 150 s / 2.4 GB at 2,500 leaves, and rspr's fast estimate is a
  3-approximation. MAST gives an exact bound for free instead: **SPR ≤ moved leaves**, since each
  moved leaf can be put back with one prune-and-regraft move. Left out until the supervisor asks
  for the number itself; nothing in MAST would change.

**The recurrence.** For internal `u` (children `u1, u2`) and internal `v` (`v1, v2`):
`M[u,v] = max(M[u1,v1]+M[u2,v2], M[u1,v2]+M[u2,v1], M[u,v1], M[u,v2], M[u1,v], M[u2,v])`. A pair
involving a leaf needs no cell — a leaf agrees with a clade iff the clade contains it, an O(1)
interval test in leaf order — so the table is internal × internal: `(n−1)²` cells of two bytes.
The kept set comes from one walk back from the roots taking the first term that reaches each
cell's value. Trees must be rooted binary, which reconciliation already guarantees
(`trees/normalise.py`); the metric checks again and refuses a polytomy by name.

**Evidence.**

| leaves | MAST (ours = phangorn) | time | table |
|---|---|---|---|
| 1,000 | 208 | 0.02 s | 2 MB |
| 2,500 | 467 | 0.12 s | 12 MB |
| 5,000 | 904 | 0.48 s | 48 MB |
| 10,000 | 1,721 | 2.1 s | 191 MB |
| 17,645 (demo) | 2,909 (phangorn crashed) | 7.0 s | 594 MB |
| 35,290 | 5,818 | 28 s | 2.4 GB |

Sizes equal phangorn's on every ladder rung it can finish and on random pairs in the suite; the
native and Python implementations keep exactly the same leaves on 150 random pairs; removing one
term of the recurrence fails the tests. The limit was set where the table is ~3 GB, as `limits.max_leaves` in `metric.json`,
which every metric now may declare and the runner enforces before the metric starts. §50 replaced
it with a memory estimate checked against a per-deployment budget.

**What the number means on the demo pair.** Only 2,909 of 17,645 leaves (16%) are in the agreement
subtree: MAST asks for one subtree both trees agree on *entirely*, and NJ and UPGMA disagree
widely. It is strict by design; the per-clade gradient (§9.1) remains the graded view.

**Not unique.** Where several agreement sets are equally large, the first term wins, so the moved
set is deterministic — and can differ from phangorn's choice, never in size. On
`((((A,B),C),D),(E,F))` against `((((A,B),D),C),(E,F))`, removing C or D are equally good; both
tools say C.

**A bug in the supervisor's script.** `mast()` defaults to `tree = TRUE` and returns a tree, so
`setdiff(t1$tip.label, mast(t1, t2))` reports **every** leaf as moved (6 of 6 on the example above;
kept as a test). The oracle calls `mast(..., tree = FALSE, rooted = TRUE)`.

**The view (web).** "Colour the trees by: Divergence / Moved leaves (MAST) / Nothing" in View
options — **one presentation at a time, each with its own legend**. Both read blue and yellow, and
their meanings differ (a clade's overlap against a leaf's place in the agreement subtree), so they
are never on screen together. With moved leaves on, leaves are blue (kept), yellow (moved) or red
(not in the other tree, as in the gradient's key); a triangle is yellow if it holds any moved leaf
and says "N of M leaves moved" on hover; branches are black; the header adds "Moved N of M leaves".
The library gained a `"categories"` mode for this rather than reusing `"membership"`, which paints
one colour for agreement only. Slices are asked under `metric=mast` wherever the comparison has it:
the gradient comes from correspondence under any metric, so switching costs no request, and nothing
read RF's own `exact` column. Where MAST was not computed the option is shown greyed with the
reason (`/status`'s `metrics_failed` for an upload), not hidden, and a link asking for it falls
back to the gradient rather than to no colour. The upload panel asks for it beside the chosen
distance, ticked by default; the API's own default stays `rf`.

Checked in the browser against the server's data: every drawn leaf's colour matched its `moved`
value across 342 leaves in both panels (136 kept, 205 moved, the one leaf only one tree has); the
mark and layout checks still pass.

**The cache (§40) is unaffected.** The 200-step request walk on the demo pair made the same 176
requests, step kind for step kind, with and without MAST in the store; five switches of colouring
made none. A slice carries one more column: +10% in the cache's estimate (7.9 → 8.7 KiB for a
50-tip view), +2–4% gzipped on the wire. Measuring it found the estimate had been charging only the
comparison arrays it named, missing `id` and RF's `exact` — 16 bytes a node, in the unsafe
direction for a byte bound. It now charges every array the block carries.

## 47. The isolate table names its own key column, TSV or CSV

**Decision.** An uploaded isolate table says which of its columns holds the tree's leaf labels:
`left_isolates_key` / `right_isolates_key` on the upload, chosen in the web app from a dropdown
filled from the file's header and pre-selecting `ST`. The table may be tab- or comma-separated —
a tab anywhere in the first line is TSV, otherwise CSV, with quotes, `""` escapes and a BOM handled.
The chosen column becomes the store's index and is recorded in its meta (`key_column`, isolate store
format 2; a format 1 store is read as `ST`, which is what every one of them was). The key column is
not a facet, as `ST` was not. The demo tables are still keyed by `ST`, and an API client that sends
a table without a key gets `ST`, the documented contract before this.

**Why.** Asked for by Daniel after his colleague's phylo-lens (`phyloviz/phylo-lens`, read at
`da642eb`), where the user chooses the column that identifies the nodes. A fixed `ST` refused every
table whose leaves are named by isolate, strain or sample id.

**What was taken from phylo-lens, and what was not.**

* **Taken:** the header read in the browser to fill the choice, the choice being required (with no
  `ST` nothing is pre-selected — taking the first column would join on a guess), and refusing empty
  or duplicated column names and an unclosed quote. Its delimiter rule is the one used here.
* **Adapted:** phylo-lens checks the column per row on the server; here a column the header lacks is
  refused **at upload**, by name, with the columns the header has. The header is one line, and the
  answer to "is this column there" should not wait for a worker minutes later.
* **Skipped, for now:** phylo-lens's slug matching (a near-miss label joined after normalisation).
  Matching here is exact after trimming, and the near misses are *reported* instead (below), so a
  wrong join cannot happen quietly. Also skipped: joining internal nodes, and replacing a table after
  upload.

**The header is read in the web app, not in the library.** The library never sees a table: the
join is the server's, and what reaches a leaf is data already keyed by its name. A table parser in
the library would be the first step towards joining in the browser, which is the phylo.io model
this project argues against. Server and client apply the same rules (`isolates/table.py`,
`web/src/upload/tableHeader.ts`), so a header accepted in the browser is accepted at upload.

**What did not match is reported, in `/status`.** Per side, `isolates.{left,right}`: rows, rows
whose key names no leaf (with up to ten examples), rows with a blank key, leaves with no rows. Kept
on the comparison row as JSON beside `metric_errors`, for the same reason (§36): the information
exists only in the worker, minutes after the request. On the demo pair keyed by `ST` it reports
686 of 17,645 leaves without rows — the 3.9% already recorded for vibrio, an independent check
that the join is the one the catalogue makes.

**A table that names no leaf does not fail the comparison.** It is almost certainly the wrong column
(measured: vibrio's table keyed by `Country` matches none of 17,645 leaves). The trees are good and
their correspondence is the expensive part, so the comparison completes, that side's table is not
stored, and the reason — with examples of the column's values and of the leaves' — is in `/status`
and is shown above the trees. Before this a table without `ST` raised in the worker and failed the
whole comparison.

**One table for both trees is now said, not inferred.** The web app sent a shared table as
`left_isolates` alone and the worker stored it for the left tree only. The right tree then found its
typing data by its *declared species* (`isolateSetsFor`), so an upload declared `vibrio` was drawn
with the **demo** vibrio table and any other got no bars. Now the upload sends `isolates_shared`,
the worker joins the table to each tree and stores it per tree (each join has its own unmatched
rows; one more copy is a few MB, removed with the comparison), and the species fallback applies only
to catalogue trees — the ones with a method, which uploads never have (§24.6). `left_isolates`
alone, without the flag, is the left tree's only.

**Checked.** CSV and TSV of vibrio's 26,629 rows build byte-identical stores. With vibrio's `ST`
column renamed `sequence_type` — so no `ST` to fall back on — and that column chosen in the upload
panel, the join report matched the `ST` upload exactly (686 leaves without rows each side; 2,546
and 2,512 unmatched rows) and the compositions of all 35,289 labelled nodes, under three columns,
were identical between the two stores; the bars drew. The upload panel pre-selects `ST`, requires a
choice without it; the layout check passes with the "not used" line above the panels.

That run found a layout bug the short test tables hid: the report is long, menu labels are
`nowrap`, and the note widened the right-aligned View options menu past the window's left edge. A
note in a menu now wraps at 380 px (`width: max-content`, so short notes stay on one line).

**One key choice, for one table or two; the menu names only the key.** The panel first had a key
select under each table. Daniel, trying it: one point of key selection, whether one table is
uploaded or two. Two tables for one comparison are two exports of the same kind of data, so they are
keyed the same way; one select under both lists only the columns both headers have, says so when
they have none in common, and sends that key as both `left_isolates_key` and `right_isolates_key`.
The API keeps a key per side — a client may key each table on its own column — and only then does
the menu name two. The **Isolate data** note in View options had carried the join report; keyed on
`Name` it read "26,629 rows joined…" while 17,348 of 17,645 leaves had no rows, a success in
appearance. It now says only *Matched to the leaves by the column "Name"*. The counts stay where a
bad column can still be changed: in the upload panel once the comparison is ready, and in `/status`.

**Cost.** The comparison view now asks `/status` on every opening, not only when moved leaves are
missing — one request, answered from the row; for the catalogue's pairs it is a 404, caught.

## 48. One release version, and a library ready to publish

**Decision.** The repository has one release version, in `VERSION` at its root (`0.1.0`), and every
manifest and lockfile that carries a version says the same: `code/{lib,web,bench}/package.json`,
their entries in `code/package-lock.json`, `code/server/pyproject.toml` and the server's entry in
`uv.lock`. `scripts/version.py` checks them (CI, and a commit hook — §49) and `set X.Y.Z` writes them all.
`/health` reports the release as `version`, read from the installed package's metadata, beside
`api_version`, the API contract's version (`1.0.0`), which a release leaves alone unless the
contract changes. The library builds to `dist/` (ESM and `.d.ts`), and CI packs it and uses it
from an app outside the workspace. Nothing is published yet.

**Why.** Preparing the first GitHub release, modelled on phylo-lens (`phyloviz/phylo-lens`), whose
`VERSION` drives its npm package, service, image and Compose file. Before this the packages said
`0.1.0` and `/health` said `1.0.0` — two numbers, neither a release. The library, the web app and
the server are developed and tested together, so a version per package would only let them drift;
a bug report naming a version should name one state of all of them. Where the library is published
(`@phyloviz/…` or not) is still to be decided, so the name is not changed here.

**`/health`'s `version` changed meaning.** It was `API_VERSION`; it is now the release. Nothing read
it — no client, test or document — and a health endpoint's version is conventionally the running
software's. The contract's version moved to `api_version` rather than disappearing: `/v1` in the
path is what clients actually depend on, and it should not move every time a release does.

**Two ways into the library, by export condition.** Each entry in its `exports` lists `source`
(the TypeScript) first, then `types` and `import` (the build). The web app enables `source` in its
Vite, Vitest and TypeScript configs (`customConditions`). So the workspace keeps what it had —
no build in the development loop, library edits hot-reloading, the Docker image building the app
from source — while an app outside the repository, which never sets the condition, gets `dist/`.
Rejected: pointing the workspace at `dist/` (a build to run before every test and a stale one to
debug), and rewriting `package.json` at pack time (a published manifest nobody reviewed).

**The check is an app outside the workspace.** Inside it, the web app reads the source and would
pass with `dist/` missing. `npm run check:package` packs the library as `npm publish` would, unpacks
it into an empty app whose only links are the library's dependencies, and there: checks the tarball
holds the build, types, README and LICENSE and no source or tests; typechecks an app against it
with `skipLibCheck: false`; bundles that app with Vite under default conditions; and imports
`/performance` in Node and runs it. Measured to fail: a manifest shipping `src` was caught (source
and test files named), and an `import` pointing at a missing file failed the bundle and the Node
import.

**Known limit: `nodenext` loses the types.** The declarations keep the source's extensionless
relative imports. Measured: an app with `moduleResolution: "nodenext"` and `skipLibCheck: true`
typechecks with every import silently `any` (a deliberate type error went unreported); with
`skipLibCheck: false` it reports 49 errors. Bundler resolution — what Vite, webpack and Next apps
use — is unaffected, and is what the check tests. The fix is a declaration bundler or explicit
`.js` extensions throughout the library; left until someone needs `nodenext`.


## 49. Linters, commit hooks, and a smoke test of the deployment

**Decision.** Four additions, after reading what phylo-lens runs:

* **Lint for bugs, not style.** Ruff with pyflakes and bugbear (`F`, `B`) over every Python file
  (`ruff.toml` at the root, so `scripts/` and the bench are covered), and oxlint's correctness rules
  plus React's rules of hooks over the library, the web app and the bench (`code/.oxlintrc.json`).
  Both are pinned in the lockfiles and fail on any finding. No formatter: `ruff format` alone would
  rewrite 52 of 90 server files and change no behaviour.
* **Commit hooks** (`.pre-commit-config.yaml`): the two linters, the typecheck, the release version
  and its script's tests, actionlint, zizmor and shellcheck for the CI workflow and shell scripts,
  and the usual hygiene (merge markers, malformed YAML/TOML/JSON, private keys, files over 1 MB,
  whitespace). ~4 s, so never worth skipping. The test suites and the package check run before a
  push instead (~75 s). CI runs every hook too, so the hooks are a convenience, not the gate.
* **A smoke test of the deployment** (`scripts/container-smoke.sh`), replacing CI's build-only
  Docker job. It starts the Compose stack under its own project, ports and volume, and checks: each
  of the API and the worker loads the native extension; `/health` reports `VERSION`; every listed
  metric is available; nginx serves the app with the intended caching, falls back to it for a client
  route, answers an unknown API path with JSON and proxies `/api/v1/`; and a comparison uploaded
  through that proxy — two six-leaf trees and an isolate table keyed by a non-default column — is
  computed by the worker for every metric, joins its table, slices, and deletes.
* **CI hygiene.** Actions pinned to commit SHAs, with Dependabot proposing updates weekly but only
  for releases two weeks old; checkouts drop their token; every job has a timeout.

**Why the smoke test, and not just the build.** The service image is built to *succeed* without
its fast paths: the native extension and TreeDiff each `|| echo` past a failed build, and the code
then falls back to Python without saying so. A build-only job passes an image that is 17× slower to
parse and missing two metrics. Measured to fail: a worker started without the extension
(`PHYLODELTA_NATIVE=/nowhere`) was refused by name. Written against the real stack, the test found
two mistakes in itself and none in the deployment.

**The rules turned off, and why.** `B008` (FastAPI's `Depends()` in a signature is the idiom, not a
bug). React's `exhaustive-deps`: it asks for each object an effect reads in its dependency list,
compared by identity — the shape of the three re-render loops in `useTypingData`. Two React
Compiler rules, `refs` and `set-state-in-effect`: 22 findings, all a known-safe pattern (fetching
on mount, clearing a result as a query empties), in an app that does not use the compiler. Two
unicorn style rules that flagged deliberate snapshots and preallocation.

**What it found.** 62 ruff findings, none a live bug: nine `B008` (the idiom above), 28 unused or
redefined imports and variables, four closures over a loop variable (each called inside its own
iteration, now bound explicitly), and 21 `zip()` calls without `strict=`. Those now say `strict=True`: in each the inputs are aligned by
construction (two columns of one slice, `np.unique`'s values and counts, a tree's labels and its
leaf mask), and if that ever stops being true the zip should fail rather than silently drop the
tail — which in a test would let a defect pass. All 558 tests pass with them. Oxlint found unused
imports and one variable in the bench. The commit hooks found one trailing space, two scripts with
a shebang and no executable bit, and that `__pycache__` was not ignored outside `code/server`.

**Why oxlint and not ESLint.** typescript-eslint supports TypeScript up to 6.0; this repository is
on TypeScript 7, whose compiler API it cannot load. Oxlint parses TypeScript itself.

**Not adopted from phylo-lens.** Path filters and a required-checks aggregator (CI here takes a few
minutes; skipping jobs saves little and adds a way to skip one wrongly); release workflows,
multi-architecture images and `npm audit` (nothing is published yet, §48); a GitLab pipeline (no
mirror). The browser checks in `code/bench/harness` stay local: they need a built store, the API, a
worker and Chrome.


## 50. A metric's memory, checked against the deployment's budget

**Decision.** MAST is declined when its agreement table would need more memory than the deployment
allows one metric run: `PHYLODELTA_METRIC_MEMORY`, read by the worker and the seed
(`docker-compose.yml`). **It has no default**: whoever deploys the app sets it, and unset there is
no budget. The fixed `limits.max_leaves = 40000` is gone from its manifest, and with nothing left
using it, from the manifest contract too: a manifest still declaring it is refused by name.
In its place, `limits.memory` names a function that estimates the bytes from the two reconciled
trees (`mast.table_bytes`), and the runner compares it with the budget before the metric starts,
as it did the leaf count (§46). The reason carries both numbers:

> declined: 40,000 shared leaves need about 3.0 GiB of memory, above this server's budget of
> 2.5 GiB for one metric (PHYLODELTA_METRIC_MEMORY)

**Why.** A leaf count knows nothing about the machine. 40,000 leaves is 3 GiB of table, which a
small VM cannot spare and a large one wastes. And on Linux, running out of memory does not raise:
the kernel kills the worker, the job is reclaimed after its 300 s lease, and after three attempts
the *whole comparison* fails, RF included. A budget sized to the machine turns that into one metric
declined by name on a comparison that is otherwise ready.

**The estimate is the table, and that is measured to be the cost.** One cell per pair of internal
nodes, two bytes while every count fits (to 65,535 leaves) and four above, exactly as `mast.hpp`
allocates it. The table is zero-filled on allocation, so all of it is resident.
`tools/measure_mast_memory.py` runs the native call on the benchmark ladder, each in a process that
only loads the prepared inputs (parsing peaks higher than MAST at small sizes and a high-water mark
cannot be reset), and compares peak memory with the estimate (`results/mast_memory.json`):

| shared leaves | estimate | measured | ratio | time |
|---:|---:|---:|---:|---:|
| 1,000 | 1.9 MiB | 2.0 MiB | 1.03 | 0.02 s |
| 5,000 | 47.7 MiB | 47.8 MiB | 1.00 | 0.5 s |
| 10,000 | 190.7 MiB | 190.9 MiB | 1.00 | 2.1 s |
| 17,645 | 593.8 MiB | 594.4 MiB | 1.00 | 6.7 s |
| 35,290 | 2,375.2 MiB | 2,377.2 MiB | 1.00 | 28 s |

The rest of MAST — the leaf intervals, the walk back, the result — is linear in the tree and lost
in the noise from 10,000 leaves up. The budget is for the metric's *own* memory: the worker already
holds the two trees and the correspondence for every metric, whatever it runs.

**Why no default.** The supervisor's decision: the limit is a configuration parameter, so it is
whatever the person configuring the app defines. A number in the code would be right for one
machine and wrong for the others. A first version defaulted to 2.5 GiB, chosen before the VM's RAM
was known (Daniel knew only of a 32 GB partition, which is disk); it was withdrawn. For scale,
2.5 GiB would admit pairs up to ~36,600 shared leaves and decline the 70,580 rung, whose four-byte
table is 18.6 GiB.

Unset is not silent: the worker prints its budget when it starts — `memory budget for one metric
not set (PHYLODELTA_METRIC_MEMORY), so MAST runs on any pair`, or `… 4.0 GiB`. The cost of leaving
it unset is the one the budget exists to prevent: a pair too large for the machine gets the worker
killed rather than a message, and `deploy/README.md` says so. Units are binary (`4G` is 4 GiB) and
a value that is not a size is refused by name, at worker start and when the metric would run —
`not run: PHYLODELTA_METRIC_MEMORY: 'lots' is not a size…` — rather than read as no budget or as
zero.

**Seen through the app.** With a 100 MiB budget, a 17,645-leaf ladder pair uploaded through the API
came back `ready` with RF, and `metrics_failed.mast` gave "need about 594 MiB … budget of 100 MiB".
The view options already showed such a reason (since §46): "Moved leaves (MAST)" is disabled, its
note "Not available: declined: …", for a user who returns to the comparison later as well as one
who just uploaded it. Under a 2.5 GiB budget the same pair computed MAST (2,909 kept, 14,736 moved); with none set, the suite
checks that every pair runs.

**Not done.**
* *A hard cap.* An estimate guards against a pair it can see coming. A process run with a memory
  limit (`RLIMIT_AS`, or MAST in a subprocess) would also catch what it cannot, at the cost of
  copying the inputs out. Not needed while the estimate is the measured cost.
* *Telling a client before upload.* `GET /metrics` does not report a metric's memory need; the
  decline arrives after upload, which is when Daniel wants the user told.
* *A budget derived from the machine* (a fraction of `MemTotal` or the container's cgroup limit).
  Rejected for now: the number would change with where the worker happens to run, and the same
  comparison could be declined on one deployment of the "same" setting and not another.


## 51. A deployment's settings in `.env`, the login ones included

**Decision.** Every setting a deployment chooses is a `${…}` placeholder in `docker-compose.yml`
and is set in `.env` beside it, which git ignores (`.env.example` lists them all). That now
includes the five `PHYLODELTA_JWT_*` settings, which were only comments to copy into the
committed compose file — so the obvious way to turn on login put a shared secret into git.

**Placeholders, not `env_file`.** Passing all of `.env` to the API would also have worked, but
`PHYLODELTA_PORT` means the host port to compose and the port the API listens on inside its
image (`Dockerfile`); a host port set in `.env` would have reached the container and moved the
API off the port compose forwards to. Naming each setting passes only those.

**Empty is unset.** A placeholder `.env` leaves out reaches the container as `""`, not absent.
Measured before relying on it: four of the five already read `""` as not configured, but
`PHYLODELTA_JWT_ALGORITHMS` used `os.environ.get(name, "RS256")`, whose default applies only to
an absent variable. Empty, it became an empty list, the server started normally, and every
login was refused as "That token is not valid for this service". It now reads empty as `RS256`,
and an empty algorithm list is refused at start by name.

## 52. Each metric declares its correspondence

*Code: `metrics/contract.py`, `metrics/registry_pairs.py`, `metrics/project.py`, the comparison
and tree slice routes, `metrics/plugins/mast/`, `web/src/comparison/metric.ts`. Brief:
`.claude/handoff/per-metric-correspondence.md`.*

**Decision.** A metric's `metric.json` says what colours its view and links its two panels:
`"correspondence": "jaccard"`, the shared best-corresponding-clade search (§9.1), which is the
default, or `"self"`, a pairing the metric's own computation produces. A slice asks for one with
`correspondence=shared` (the default, exactly what was served before) or `correspondence=metric`
(whatever the requested metric declares). MAST is the first metric with its own.

**Why.** A comparison view shows two things: the metric's number, and a correspondence — per node,
a score for its branch colour and a counterpart in the other tree, which the jump and the linked
highlight follow. Until now the second was always Jaccard, whatever the number was. So the colours
said "leaf-set overlap with the best matching clade" while the header said moved leaves, and the
two could disagree. §9.1 was right that the search should not be rewritten per metric, and it
still is not. What it got wrong was treating one correspondence as the only one. The supervisor's
answer to the plan (2026-11-06) set what this has to show: that the solution is **adaptable and
supports several metrics**.

**The contract.**

* `correspondence` is one of `jaccard` and `self`. Anything else is refused by name, with the
  names that exist. A misspelt `"self"` read as the default would colour the trees by something
  the metric never said.
* `self` means the metric returns two **reserved columns**, `similarity` (`float32`, semantics
  `ratio`) and `corresponds` (`uint32`, semantics `index`). They have the shared correspondence's
  meaning and storage, so every reader handles both the same way. The manifest must declare both,
  with exactly those types. A metric that doesn't declare `self` may not use either name, so no
  name means two things.
* The scaling rule is the shared one's: a value at **every** node, for its whole subtree, so a
  collapsed wedge is drawn from its own row at any tree size (§5).

**Storage: in the metric's own directory, not a new one.** The brief proposed
`pairs/<id>/correspondence@<name>/`. That was dropped once the contract made the two columns
ordinary metric columns. They are written, versioned, projected and deleted with the metric that
produced them. A new directory kind would have needed its own listing, retention and
`available()` exclusion: §10.5 is the bug that exclusion already caused once. The only new step is
in `project()`: a `corresponds` column points into the *other* tree, so it is translated through
that tree's index exactly as the shared one is. The reserved name is what makes that safe.

**Serving.**

* `registry_pairs.correspondence_for` is the one place that decides. `shared` is always the pair's
  Jaccard. `metric` is Jaccard again for a metric that declares it, and the metric's own columns
  for one that declares `self`.
* The response names what it served: `comparison.correspondence` is `"jaccard"` or the metric's
  name. A metric's own two columns are served in `similarity` and `corresponds`, never again under
  `columns`.
* `order=difference` ranks by the correspondence being served, cached per (pair, side,
  correspondence). "Most different first" then means what that metric calls different.
* A stored result computed before its metric declared `self` is refused with **409
  `correspondence_not_computed`**, naming the `compute-pairs` command. It is never served from
  Jaccard instead: the view would then say it showed the metric's pairing while showing another.
  The shared correspondence of the same pair is untouched. MAST's version stays `1`, because its
  numbers mean what they did, so a deployed store keeps working as it was. Only the new view needs
  `compute-pairs --metric mast` once.

**MAST's own correspondence.** The agreement subtree is itself a pairing:

* a clade's `similarity` is the share of its leaves in the agreement subtree (1 wholly kept, 0
  wholly moved; a leaf's own 1 or 0);
* its counterpart is the LCA, in the other tree, of its kept leaves. A clade that keeps none is
  linked by all its leaves, so a jump from it lands where they are; its 0 already says MAST does
  not pair it. A leaf is linked to itself, kept or moved.

The LCA of a leaf set is the LCA of its first and last leaf in the other tree's order. So one fold
up the tree for the lowest and highest kept position, and one vectorised LCA query, give every
node's counterpart.

**One comparison is one metric (Daniel, 2026-11-07).** The first version of the view offered a
metric's own correspondence as one more entry under "Colour the trees by", beside the shared
divergence and MAST's leaf view. Shown to Daniel, it was the wrong model: MAST appeared twice, the
header could read RF while the trees showed MAST, and the upload form treated MAST as an extra
ticked beside "the" metric. MAST and SPR are metrics in their own right, so a comparison is made
by **one** metric and is read only as that metric declares:

* **Listing:** `/datasets` lists a pair once **per metric** (`PairSummary.metric`). A metric that
  declined is listed as its own failed comparison, with the reason in `error`. The store and the
  row are unchanged: a pair computed with several metrics is still one directory and one row,
  listed several times. `DELETE …?metric=` removes one metric's comparison and keeps the pair's
  others, while the last one takes the trees with it as before. The demo is one example per
  metric (§53).
* **Upload:** one **Metric** list, MAST in it like any other. The "Also find moved leaves" checkbox
  is gone.
* **What colours the trees** is declared by the metric: `presentations` in `metric.json`, each
  `gradient` (the branches, by the metric's correspondence) or `categories` (each leaf by one
  or more disjoint `count` columns, 0 or 1 at a leaf: `categories[0]` names a leaf in none,
  `categories[i]` a leaf in `columns[i-1]`; a collapsed clade by how many of its leaves are in
  each, and coloured by the last it holds any of). Colours are spread over the ramp, so two
  categories are its blue and yellow ends, three add its middle teal. A metric that declares none gets one gradient, from its correspondence: "Divergence" for the
  shared one. The View menu offers **exactly** these, plus Nothing. RF offers
  Divergence. MAST offers "Share of each clade kept" (branches) and "Kept or moved" (leaves): its
  leaf view, which was MAST code in the web app (§46), is now this declaration, and the web code
  names no metric.
* **The header** shows the comparison's own metric: `headline` in the manifest names the scalar
  and what it is out of (MAST: moved of `n_leaves`, "Moved leaves 14,736 of 17,645"). RF's and
  triplet's special cases stay.
* **Slices** are always asked under the comparison's metric with `correspondence=metric`, so the
  colours and the jump both follow what that metric declares. `correspondence=shared` remains the
  API default, for clients that never ask.
* **URL:** `m=<metric>` names the comparison, `cb=<presentation>` the colouring. Old links still
  open as meant: `mv=1` is MAST by its leaves, `own=mast` MAST by its branches, `g=0` nothing.

**Evidence that it is adaptable, asserted rather than argued.**

* **A metric nobody wrote server code for:** `test_a_new_metric_brings_its_own_correspondence_with_no_server_code`
  adds a plugin directory, a manifest and one function, to a copy of the shipped plugins. Through
  the real upload, worker and routes, it is listed by `/api/metrics` as `self`, computed, served
  with `correspondence: "toy"` and its own values, and ordered by its own similarity. No line of
  server code knows its name.
* **A metric the web code has never heard of:** `metric.test.ts` gives `quillwort`, an invented
  name, its declared presentations and its declared headline, from the declaration alone.
* **One comparison per metric, through the API:** a pair uploaded with `rf,mast` is listed as two
  comparisons. A declined MAST is listed as a failed comparison with its reason. Deleting MAST's
  keeps RF's, deleting a metric the pair lacks is refused by name, and deleting the last takes the
  trees. A malformed presentation (an unknown kind, a categories column that is not a count, no
  category labels, a repeated name) is refused by name.
* **Nothing changed for what existed:** a slice without the parameter is identical to one with
  `correspondence=shared`. A metric that declares Jaccard serves the same values under either.
  The 588 existing server tests and 189 web tests pass unchanged.
* **MAST's pairing is the one its definition gives:** on 60 random pairs of 14 leaves, every node
  of both trees scores its share of kept leaves and points at the *smallest* clade of the other
  tree holding them.
* **On the demo pair (17,645 leaves):** MAST takes 7.0 s with its correspondence, as it did without
  (§46). Its stored result grows from ~280 KB to 828 KB, the two columns' 8 B/node/side. The root
  scores 0.165, i.e. 2,909 of 17,645 leaves kept. `tools/validate_navigation.py` passes under both
  correspondences: every leaf of both trees jumped both ways, 0 mislabelled, 0 under the 20-leaf
  floor, 0 not drawn. (The tool had been broken since §40 added `around`, a parameter it never
  passed to the route function. It now passes every parameter, and takes a metric name to jump by
  that metric's own correspondence.)
* **In the browser:** the home screen lists one comparison per metric (§53). The MAST comparison heads "Moved leaves 14,736 of 17,645" and offers only its two
  colourings and Nothing. Its branches go mostly to the diverged end, as an agreement subtree
  holding 16% of the leaves says they should. The RF comparison heads "RF 13,650" and offers
  Divergence and Nothing. A jump under MAST's correspondence lands on the leaf and marks it.
* **The walks** (seed 11, 200 steps; both harness scripts now strip a view query such as `?m=mast`
  from the pair before reading the tree ids): `check_marks.mjs` lights the node the slice names at
  every step on the RF and on the MAST comparison. Under the shared and the MAST correspondence,
  `measure_requests.mjs` counted 176 requests either way, step kind for step kind. MAST's own
  correspondence costs no request the shared one does not.

| what adding a metric takes | before | now |
|---|---|---|
| a number only (rf-treediff) | a directory with `metric.json` (§11) | the same |
| a number and per-node columns (RF, MAST) | the directory, plus its function | the same |
| its own colouring and pairing | not possible: the view was always Jaccard | the same directory, `"correspondence": "self"` and two more columns; **no server or web code** |
| its own leaf view | MAST-only web code (§46) | a `categories` presentation over a `count` column in its manifest |
| its own number in the header | RF and triplet only, by name in the web code | `headline` in its manifest |

**Branches whose value says nothing are grey** (`min_leaves` on a gradient). A leaf always
matches itself under Jaccard, is always one piece under SPR, and holds no triple; a clade of two
holds no triple either. Each scores 1 by construction, so on the ramp it was strong blue: agreement
that nothing measured, which "absent data must look absent" forbids. A gradient now declares the
clade size below which its score says nothing — the shared Divergence 2, SPR's "How intact" 2,
triplet's 3; MAST's "Share kept" 1, since a leaf's 0 or 1 there is its answer — and those branches
are drawn grey with a legend row of their own ("A leaf: nothing to measure"), in the library as a
third branch state beside a value and absent (`isUnmeasured`, `setUnmeasured`). It is checked
after a missing value, so a leaf only one tree has stays red. Not NaN from the server, which
already means "no counterpart". The exported report names it too.

**Not done here.** The gradient legend's ends read "Identical" and "Diverged" for every metric, so the menu
note is what says what the score means. The exported report does not
yet say which correspondence coloured it. SPR is built (§53), and triplet's own correspondence
(§54).

### 52.1 Adding a metric: what it takes

What is spread over §3.5, §9, §10.6, §11, §36, §42, §50 and this section, in one place, for
someone adding the next one.

1. **A directory** under `code/server/src/phylodelta/metrics/plugins/` holding `metric.json`.
   `registry.discover()` finds it. There is no list to register it in.
2. **The manifest** (`MetricManifest.from_json`, `metrics/contract.py`):
   * required: `name`, `title`, and `kind`. `python` needs `entrypoint` (`"module:function"`).
     `subprocess` needs `command`, with `input`, `parse` (regexes for the scalars) and
     `timeout_s` (§11). The program is a path (`${native}/treediff/treediff`) or a bare name
     looked up on `PATH` (`Rscript`, `java`); a token with a directory in it is never looked up;
   * **a `subprocess` metric returns numbers only.** Its summary scalars, parsed from stdout, and
     nothing per clade: no `columns`, no `correspondence: "self"`, no `categories` presentation.
     It is coloured by the shared correspondence, like every metric that brings none (§11.5);
     per-clade output needs a `python` metric, which may itself run a program (`spr` runs rspr);
   * `version`: bump it whenever the numbers' meaning changes. A stored result from another
     version is refused with a 409, not served (§34.19);
   * `description`, `capabilities`, and `reference` (one citation, by DOI or link, §42);
   * `limits.memory`: a `"module:function"` estimating the bytes a pair needs. Above the
     deployment's budget the pair is declined by name (§50);
   * `outputs.summary` (labelled scalars) and `outputs.columns` (per-node: `name`, `dtype`,
     `semantics`, `render`, `label`, `description`). A frontend can render a column it has never
     seen from these;
   * `correspondence`: `jaccard` (default) or `self`, with the two reserved columns (this section).
   * `presentations`: how its result may colour the trees, `gradient` or `categories`; the View
     menu offers exactly these (this section). Optional: without them it gets one gradient. A
     `gradient` may name the two ends of its colour bar, `"legend": ["low end", "high end"]`;
     without it the legend reads "Identical / Diverged", which describes the shared
     correspondence (§55.4).
   * `headline`: the summary `key` its comparison's header shows, `of`, what it is out of, and
     `to`, when the number is a range (SPR, §53).
   * `requires`: programs it runs, as paths (`${native}/rspr/rspr`) or names on `PATH`. Where one
     is missing it is listed as not installed, whatever its kind (§53).
3. **What the code returns:** a `MetricResult` with the summary scalars and, per side, every
   declared column at every node, in **reconciled** indexing. The pipeline projects onto the stored
   trees; the metric never does. `validate_result` refuses a missing, extra or mistyped column
   before anything is written. A metric that cannot run raises `MetricFailed` with a reason: the
   comparison still succeeds, and the reason reaches the person who asked (§36).
4. **What it gets for free:**
   * reconciliation, and the leaf maps between the trees;
   * the shared correspondence, as an input, and its view and ordering, if it brings none;
   * projection, storage, slicing, `order=difference`;
   * `/api/metrics`, the upload form's choice (§30), and the failure report;
   * for a `python` metric, in-process speed. For `subprocess`, any language.
5. **To make it live:** `phylodelta compute-pairs --metric <name>` on an existing store (repeatable
   with other metrics; they share the shared work), or choose it when uploading. A worker computes
   what the upload named. Each metric computed for a pair is listed as its own comparison.
6. **Its tests:** an oracle where one exists (phangorn for MAST, TreeDiff for RF), small trees whose
   answer is known by hand, and the shipped-manifest tests, which every manifest must already
   satisfy (`test_metric_manifest.py`).

## 53. SPR, a metric of its own, by rspr

*Code: `metrics/plugins/spr/`, `native/build_rspr.sh`, the server `Dockerfile`. Measurements:
`.claude/handoff/rspr-measurement/`.*

**Decision.** `spr` is a metric: the rooted subtree-prune-and-regraft distance, with its agreement
forest as its own correspondence. It is computed by **rspr** (Whidden; v1.3.1, commit `4530e11`,
pinned), run as a separate program, and reported as a **range** unless the exact value is small
enough to search. It is one of the four demo comparisons.

**Why SPR, beside MAST.** MAST answers which leaves both trees arrange identically; SPR answers
how many moves turn one tree into the other, and which leaves moved **together**. A clade of 100
leaves that moved as one is 100 moved leaves to MAST and one move to SPR. For rooted trees,
**rSPR = MAF − 1** (Bordewich & Semple 2005): cut both trees into the fewest blocks that each tree
arranges identically, and every block beyond one is a move. Checked here before relying on it,
by breadth-first search over every SPR move against brute-force forests: equal on all 12,250
rooted pairs of 4–6 leaves. Unrooted it fails (uMAF − 1 is TBR, which was below uSPR on 180 of
5,460 pairs of 6 leaves). `phangorn::SPR.dist`, which the supervisor's script uses, unroots both
trees and estimates: it was below the exact unrooted SPR on 570 of 2,000 pairs, and below even TBR
on 558. It is not this metric's oracle.

**Why a range.** Exact rooted SPR is NP-hard. rspr's exact search is exponential in the
distance, and did not finish in 600 s at 1,000, 2,500 or 5,000 leaves of the ladder, where the
distance is at least 147. Its linear-time 3-approximation finds a forest of `a` blocks beyond the
root's with `d ≤ a ≤ 3d`. So the metric reports `spr_lower = ⌈a/3⌉` (from the plain approximation,
whose guarantee that is) and `spr_upper` = the best forest found (the plain or the quadratic
`-cc` one). The header shows "SPR distance 1,905 to 5,653" on the demo pair, and one number when
`exact` is true. The exact search is tried only when `spr_lower ≤ 100`, for at most 10 s; beyond
that it cannot finish, and trying cost the demo pair 10 s for nothing.

| leaves (ladder) | `-approx` a | `-cc` a | time | peak | SPR range | MAST moved |
|---|---|---|---|---|---|---|
| 1,000 | 441 | 429 | 0.01 s | 8 MB | 147–429 | 792 |
| 2,500 | 1,018 | 1,007 | 0.03 s | 17 MB | 340–1,007 | 2,033 |
| 5,000 | 1,850 | 1,835 | 0.05 s | 31 MB | 617–1,835 | 4,096 |
| 10,000 | 3,451 | 3,415 | 0.09 s | 60 MB | 1,151–3,415 | 8,279 |
| 17,645 (demo) | 5,714 | 5,653 | 0.23 s | 104 MB | 1,905–5,653 | 14,736 |
| 564,640 | 182,848 | 180,896 | 8.5 s | 3.1 GB | — | — |

(Apple M4, on battery, so indicative only. Rungs above 17,645 are synthetic, and `a` doubles
exactly per rung, so they measure cost and not distance.) The whole metric, both rspr runs and
the per-node columns, is **0.4 s** on the demo pair in the pipeline. Its upper bound is about 2.6×
tighter than MAST's moved leaves, and unlike MAST it reaches 564,640 leaves. Memory is declared
for the budget (§50) as 6 KB per leaf, from the 3.1 GB peak.

**Reading rspr's output, checked rather than assumed.** Leaves are sent as `L0..Ln`, so no label
can collide with Newick syntax or with `p`, which is how rspr prints the root when the root ends up
in a block of its own. The root's block is the one holding `p`, else the first printed. That rule
was checked on 1,020 forests (approximate, `-cc` and exact) of random pairs of 5–8 leaves: with the
root added to the block it names, every forest is a valid agreement forest in both trees, and
printed blocks always number the distance plus one. The metric's own tests then check every block
of every forest it draws for agreement, rather than trusting rspr.

**Per node.**

* `similarity`, **how intact the clade is**: `1 − (pieces − 1) / (leaves − 1)`, where `pieces` is
  how many blocks its leaves fall into; 1 in one piece, 0 with every leaf alone; a leaf is 1. The
  blocks of an agreement forest are vertex-disjoint in each tree, so at most one block crosses the
  branch above a clade: `pieces` = the blocks rooted inside it, plus one if any of its leaves
  belong to a block rooted above. That makes it one prefix sum, not a set per clade.
* `grouped` and `alone`: the same leaves split by the size of their block — a moved block of two
  or more (moved together: what SPR says and MAST cannot) or of one (moved alone: what MAST would
  also have said). Disjoint, so they add up to `moved`; on the demo pair 3,421 of the 5,654 blocks
  are single leaves.
* `moved`: the clade's leaves **outside the forest's largest block**; a leaf's 1 or 0. Not "outside
  the root's block", as first written. On the demo pair the approximation left the root in a block
  of its own, so every one of 17,645 leaves read as moved, which is true of that forest and says
  nothing. SPR moves every block but one, and which one is where the root is put; the largest
  block (448 leaves on the demo pair) is the backbone the view keeps. The number of moves stays
  the summary's.
* `corresponds`: the smallest clade of the other tree holding the clade's leaves; a leaf, itself.

Presentations: "How intact each clade is" (branches; a leaf, always one piece, is grey) and
"Largest block, moved together or moved alone" (leaves): four kinds of leaf — in the largest
block (blue), moved with others (teal), moved alone (yellow), only in one tree (red) — from the
`grouped` and `alone` columns. Version 2 of the metric, for those two columns.

**Running it.** `spr` is a `python` metric that runs a program: the first such. It says so under a
new manifest field, `requires` (`["${native}/rspr/rspr"]`), which `is_available` checks for any
kind, so it is listed as not installed where rspr is not built, as TreeDiff's metrics are. rspr is
GPL-3.0 and is never linked or vendored. `native/build_rspr.sh` fetches the pinned commit and
compiles it without the Makefile's `-march=native`, which would tie the image to the build
machine's CPU. The Dockerfile builds it and ships only the binary. `deploy/README.md` says to
offer its source with a distributed image.

**The demo is one example per metric** (Daniel, 2026-11-07): the vibrio NJ and UPGMA trees by RF,
MAST, SPR and triplet. That pair is where a comparison means something (the same isolates, two
methods). The cross-species clostridium pairs are no longer built for it, though uploading them
still works. A metric whose program is not built is skipped, by name.

**Tests** (`test_metric_spr.py`, 11):

* the exact distance on small pairs, including one checked by breadth-first search;
* the range holding the exact value when the approximation is forced;
* on 25 random pairs of 16 leaves, every block agreeing in both trees, and every node's three
  values matching their definitions;
* the lower bound being ⌈a/3⌉;
* labels never reaching rspr;
* unavailable without rspr;
* the demo's four metrics;
* an upload by SPR listed as its own comparison and served with its own correspondence.

**Not done.** A third leaf category, "moved alone" (3,421 single-leaf blocks on the demo pair),
needs `categories` widened (§52). rspr's cluster reduction, which can make the exact search
feasible on large but locally similar trees, is not used: its forests come per cluster and would
need joining.

## 54. Triplet's own correspondence, from TreeDiff's own counts

*Code: `metrics/plugins/triplet_treediff/`, `native/patch_trip_sht_nodes.py`,
`native/build_treediff.sh`. Measurements: `.claude/handoff/triplet-measurement/`.*

**Decision.** `triplet` colours each clade by **the share of its own triples that both trees
resolve alike**, as its own correspondence (§52): "Triplets grouped alike". Until now a triplet
comparison showed the triplet number over Jaccard colours, which measure something else. The
counts come from TreeDiff's `trip_sht` itself, patched to write what it already computes.

**Why it is exact, and adds up.** A triple is decided at exactly one node of a tree: the smallest
clade holding all three leaves, where two sit under one child and the third under the other. So
the distance splits over the nodes. With `d(v)` the disagreeing triples decided at `v`, a clade's
`D(A)` = the sum of `d` over its subtree is the triplet distance between the two trees restricted
to its leaves. Its score is `1 − D(A) / C(|A|, 3)`. At the root that is 1 minus the normalised
distance in the header, so the colours add up to the number. A clade of fewer than three leaves
holds no triple and scores 1. Unlike Jaccard, a clade with exactly the same leaves in both trees
can still score low: Jaccard sees its leaves together, triplets see them arranged differently.

**Where the counts come from.** `trip_sht` walks the first tree with the smaller-half trick. At
each node, once the smaller child's leaves are coloured, `values2[0]` is the number of triples
decided there that the second tree resolves alike, and the program only adds those up. The patch
records each one and writes them, one per node in pre-order, to the file named by a third
argument. The printed distance is untouched. It is a script, not a diff (`patch_trip_sht_nodes.py`):
the source has CRLF line endings, which a diff rewrote line by line, and each of its four
replacements is asserted to apply exactly where expected, so an upstream change fails the build by
name. `build_treediff.sh` builds `trip_sht_nodes` beside `trip_sht`, and the image ships it. The
metric runs it once each way, for both trees' nodes, and refuses unless the per-node counts add up
to the printed distance in both directions. Node numbering is `trip_sht`'s parse order of the
Newick, which is our pre-order because we write the Newick (`spr._newick`).

**Checked before building on it (the brief's gate).**

* On 320 random pairs of 3–10 leaves, every node's count equals a brute-force count of the triples
  decided there and resolved alike, and the counts sum to the distance.
* On every ladder rung, reconciled as the metric receives them, the patched program prints the
  original's distance, the counts sum to it, and it costs the same:

| leaves | `trip_sht` | `trip_sht_nodes` | peak | distance |
|---|---|---|---|---|
| 1,000 | 0.03 s | 0.03 s | 2 MB | 81,869,156 |
| 10,000 | 0.89 s | 0.87 s | 4 MB | 77,907,165,286 |
| 17,645 (demo) | 2.24 s | 2.26 s | 5 MB | 427,072,406,574 |
| 70,580 | 11.4 s | 11.3 s | 16 MB | 1,708,289,626,296 |
| 564,640 | 109 s | 104 s | 116 MB | 13,666,317,010,368 |

(Apple M4, on battery: indicative.) The metric runs it twice, so 4.4 s on the demo pair in the
pipeline and about 3.5 min at 564,640 leaves, offline. The ladder files at 17,645 and above are
raw, with ST 211 on one side only. `trip_sht` assumes identical leaf sets and aborts on them
(`Assertion failed: (i < m_size)`), which is why the metric only ever gives it reconciled trees.

**Triplet is no longer configuration only.** It was §11's example of a metric added without code,
a manifest and a regex. Per-node counts are more than a scalar pattern can parse (§11.5), so it is
now a `python` metric that runs a program, declared with `requires` like SPR (§53). The claim
itself still holds and is still asserted, on `rf-treediff`, which is a manifest alone. The number
is TreeDiff's, unchanged, so its version stays `1`. A deployed triplet result has no per-node
columns and is refused by name (409) under the new view until `compute-pairs --metric triplet`
recomputes it.

**What it does not give.** A per-leaf share (the triples containing a leaf) is not in these counts,
which are per node only. A clade of fewer than three leaves holds no triple and scores 1 by
construction, so its branch is drawn grey, not blue (`min_leaves: 3`, §52).

**Tests** (`test_metric_triplet.py`):

* a moved leaf's two disagreeing triples, at the root and at the clade they sit in;
* every clade of 20 random pairs of 9 leaves against brute force, both trees;
* counts that do not add up are refused, and so is a non-binary tree;
* the patch script applies to CRLF source and refuses a source it does not recognise.

---

## 55. The supervisor's review against Phylo.io 2.2.5: what the view gained

*Asked for after the supervisor compared the two tools side by side (v0.3.0). Code: `App.tsx`,
`useUrlState.ts`, `api/sliceCache.ts`, `comparison/siblingOrder.ts`, the library's
`clade_shape.ts` and `model.ts`, `metrics/runners.py`, `metrics/contract.py`.*

### 55.1 "Most different first" is offered, not only served

`order=difference` (§6.1) existed in the API and the client and nothing in the app set it. It is
now a View option, "Open clades: Largest clades first / Most different first", default size. It is
in the URL (`o=difference`, written only when it is not the default, so an old link opens as it
always did) and in the slice cache key (`|diff`): the difference order is another node set for the
same root and budget, and serving one order's slice for the other would be the stale-cache bug §35
exists to prevent. The jump's one-request `around` slice carries it too, so a jump lands in the
order the panel is drawn in. Tested on the vibrio pair at a budget of 50, both trees: the node sets
differ, and the difference order draws a clade with similarity below 1 that the size order leaves
inside a wedge.

### 55.2 Wedges in proportion, against the largest on screen

**The complaint.** Height grew with log₂ of the leaves, calibrated to the leaves the view stands
for. At the app's 0.12 and 0.42 of a 14 px row against vibrio's 17,645 leaves, a 2-leaf wedge had a
half-height of 2.0 px and a 13,349-leaf one 5.8 px: about three times, but six thousand times the
leaves, and on screen the two read as near enough the same.

**Decision.** The clade-shape operator takes `scale: "linear" | "log"` and `reference: "view" |
"largest-drawn"`. Linear is `min + (leaves ÷ reference) × (max − min)`; log is the formula as it
was. "largest-drawn" makes the top of the scale the largest wedge currently drawn, so that wedge is
always full height. **The library's defaults stay `log` and `view`**, so no other user of the
library sees a change. The app uses linear with largest-drawn, "Wedge size: proportional", and offers
"logarithmic" as the other choice, in the URL (`ws=log`, only when not the default) and **not** in
the slice cache key, because it changes only the drawing.

**Why both scales.** Linear is the one where a clade twice the size is drawn twice as tall, which is
what the eye assumes; it is also the one where every small clade is near the minimum. Log keeps a
two-leaf clade visibly different from a one-leaf tip and the eye reads orders of magnitude. Neither
is wrong; they answer different questions, so both are offered and the one that matches the
complaint is the default.

**Why largest-drawn for linear, and what it costs.** Against the view, a linear scale draws every
wedge as a sliver whenever the clades on screen are small beside the whole tree — which is most
views after a zoom-in. Against the largest drawn, the differences on screen use the full range. The
cost is stated rather than hidden: **a clade's drawn size depends on the view**. The same clade is
drawn smaller beside a bigger one, and heights are comparable within one view, not across two. The
hover says the exact count (below), which is what to read when the number matters.

**The range.** The maximum half-height rises from 0.42 to 0.5 of a row: two full wedges side by side
exactly fill their two rows. That is safe only because of `fitRows`, a new option the app turns on:
when the rows on screen are closer than two maximum half-heights — expand all, or zoomed out —
every wedge is scaled down by one factor, so their proportions survive and the tallest still fits
its row, with half a pixel between neighbours. Tested with forty wedges at a 40 px maximum, rows far
closer than that: no two overlap. The length along the branch stays fixed. Phylo.io scales length
with the clade's mean depth, but a slice does not carry the depths of the leaves it hides, and
inventing them would draw a value the server never sent.

**The hover count.** The wedge's `title` said "13,349 leaves" and was never shown: the overlay is
`pointer-events: none` so clicks reach the canvas, and that also stops the browser showing a
title. The operator now draws its own tooltip on hover (`hoverCount`), above the node, clear of the
comparison operator's, which goes below it.

**The report** draws the wedges the screen draws by construction: `snapshotViewer` rasterises the
operators' DOM overlays, the wedges among them, rather than drawing them again, so there is no
second implementation of the scale to keep in step.

### 55.3 Order one tree to match the other

Phylo.io's "Equalize trees → Reorder" rotates one tree's siblings so the clades both share come out
in the same order. Here it is a View option, "Siblings: Order to match the other tree", done in the
browser through the library's `ChildOrder` comparator, `orderByKey`: the right panel sorts each
node's children by their counterparts' stored ids in the left tree (`corresponds`), and children
with no counterpart go after the matched ones in their usual order. **The left panel is the
reference and is drawn in its stored pre-order** while the option is on. Pre-order is the one order
the right panel can know for counterparts the left panel does not draw — a counterpart folded into a
wedge still has a stored id — whereas the default order by name would need the left panel's drawn
rank of every counterpart, which it has only for what it shows. Two siblings whose counterparts
are in disjoint clades then come out in the order those clades are drawn on the left.

It changes the drawing and nothing else: no clade, value or id, so no slice is fetched and the cache
key does not change. Tested on the real slice fixture, that every node keeps its parent and its
value under the order, and that matched children are in their counterparts' order.

### 55.4 Two plug-in fixes

* **A program on the system path.** A `subprocess` metric's command, and any `requires`, had to be a
  path that exists (`Path.exists`), which rejected `Rscript` or `java`, installed in a different
  place on every machine. A token with a directory in it is still a path and must exist as written;
  a bare name is looked up on `PATH` (`shutil.which`), as a shell would. `resolve_program` is the one
  place both `is_available` and the runner ask.
* **The legend's words come from the metric.** A `gradient` presentation may declare `"legend":
  ["low end", "high end"]`; the app and the exported report use it, and fall back to "Identical /
  Diverged", which describe the shared correspondence, when it does not. The labels are written as
  text, never as markup, since they now come from configuration the library has never seen.
* **A `subprocess` metric returns numbers only**, and the manifest reader now refuses one that
  declares per-node columns, rather than letting `validate_result` refuse every result minutes into a
  build. Per-clade output is a `python` metric's, which may run a program itself (§52.1, §11.5).

## 56. Re-rooting makes a new comparison

*Asked for by the supervisor, as Phylo.io offers it. Code: `trees/normalise.py` (`reroot`),
`rerooting.py`, `POST /api/v1/comparisons/{id}/reroot`, `precompute/jobs.py`, `db/models.py`,
`App.tsx`, `comparison/menuItems.ts`.*

**Every metric here is rooted.** RF counts clades, and a clade is a rooted notion; triplet, MAST and
SPR all read the root. A tree re-rooted is therefore a different tree to every one of them, and its
comparison has to be computed again — there is no cheaper update to make, because the correspondence
and every metric are functions of the rooted clades.

**Decision.** A re-root is a new comparison, built as an upload is. The request only checks — the
owner, the state, the side, and the node against the stored parent column (`check_reroot`, three
reads) — and hard-links both stored trees into a bundle (`uploads.accept(linked=…)`), queued with the
original's metrics. The worker re-roots one tree and stores both through `ingest_tree_arrays`, the
same canonical checks as `ingest_tree_file` without the parse, then runs the same `compute_pair`.
The unchanged tree becomes an independent store too — identical structure and node ids, since a
stored tree is already canonical — and the new comparison shares nothing with the original. (Until
v0.3.1 the request did the re-root and wrote both trees as Newick; see the end of this section.)

**The algorithm** (`reroot(arrays, node)`): a new root at the **midpoint** of the branch above the
node; every parent pointer on the path from there to the old root reversed, each reversed node
taking the length of the edge that used to lead down to it; and the old root, now unary, removed
by `suppress_unary` (§1.4), which adds its two edges together. NaN — "no length given", which the
pruned ladder rungs are throughout — stays NaN: half of NaN is NaN, and the suppression already
treats NaN as nothing to add. Every leaf-to-leaf path length is unchanged. It is iterative and
**linear in the number of nodes** (a test checks that four times the leaves costs well under eight
times the time), so the cost of the action is the cost of building the comparison, nothing more.

**Refused by name**: the root (there is no branch above it); a child of the root, because rooting on
its branch splits the root's two edges differently but gives the same rooted topology, so every
metric would answer as before; an id outside the tree. These three come back from the request at
once. A tree that would become deeper than the 16-bit depth column holds is known only from the
whole tree, so that one is the worker's: the new comparison fails with the reason, and the original
is untouched, as for any failed build. The menu disables the same items with the
same reasons, so the round trip that could only fail is not made.

**Only "Re-root here".** Phylo.io also offers "Equalize trees → Reroot", rooting one tree as the
other is rooted, and it was built here as a second mode. The decision (2026-11-13) was to offer only re-rooting
above a node the user chooses, so it was removed again: the request takes a `node`, always.

**Ids must stay new.** A re-root renumbers almost every pre-order id, and an id is what everything
holds: the server keeps a reader and a label index per tree id in every process (`trees/registry.py`),
the browser's slice cache keys on it, and the URL and every shared link name node ids
(`#/c/<pair>?l=3,900`). Rebuilding under the old ids would attach the old tree's values to the new
tree's clades in every process that had read it, until it restarted. So the new comparison has new
ids, opens at its root with the current budget, and the cache starts clean.

**Typing data is copied by leaf label.** The original's raw tables were discarded when it was built
(§26), so they cannot be re-joined. They do not need to be: an isolate store is keyed by the leaf
label, the ST (§7.3), never by a node id, and a re-root changes no label. So the job copies each
side's `isolates/<old id>` to `isolates/<new id>`, registers it, and copies the join report. A copy,
never a shared directory, so deleting either comparison cannot take the other's data. A table shared
by both trees was already stored once per tree (§47), so there is no special case. Tested: the bar
charts and filters give the same counts for the same STs after a re-root.

**The original.** Kept by default, and marked `superseded_by` once the new one is ready: the list
says so, the original's view says so with a link, and the new one's header has "Back to the previous
rooting". With `replace`, which the dialog asks to be confirmed, the original is deleted through the
same deletion as the delete endpoint, once the new one is ready, and a record of old id, new id,
owner and date is kept so that **its owner's** old links answer 410 `comparison_rerooted` with where
it went, and the app shows a notice with a link, not an empty page. Everyone else gets the same 404
as for an id that never existed (§22): the record is read only under its owner. Deleting the new
comparison removes the record; replacing it in turn repoints the records that led to it.

**Failure leaves the original untouched.** Nothing about the original changes until the new
comparison is ready, so a re-root that fails is only a failed new comparison: the user stays on the
original throughout, sees the build's progress in the header, and gets the reason if it fails.
(The original stays on screen but is no longer usable while the build runs: §57.)

**The header shows the number before and after.** The original's summary per metric is kept on the
new comparison's row at the moment of the re-root, so "before re-rooting" is there even when the
original has been replaced.

**What it costs.** The time of a full build, seconds at a few thousand leaves and minutes near
500,000 (Table 8), and the disk of a second comparison while the original is kept. Table 24 measures
it against Phylo.io, which recomputes its whole comparison in the page after a re-root.

**Two fixes after release (v0.3.1), found by a read-only audit (2026-11-14).** The "moved" note was
written even when the replace's delete found nothing — the user had deleted the original by hand
while the new one built, or a second replace had — so an ordinary deletion answered 410, against
§22; it is now written only for a deletion the re-root made. And `reroot` rebuilt the 16-bit depth
column with no overflow check, though re-rooting can make a tree deeper than it was (two long
chains under one root double it); past 65,535 it would have wrapped silently and given the
correspondence search wrong ancestors, so it is refused by name, as the parsers already refuse it.
Neither path ran in the v0.3.0 campaign (every re-root kept its original; the deepest ladder tree
is 474 levels), so its results stand for v0.3.1.

**The re-root moved into the worker, without a Newick round trip (after v0.3.1).** The audit's third
finding: the request read both trees in full, re-rooted one and wrote both as Newick before
answering 202 — size-dependent work §23.1 keeps out of a request, over 7 s of API time at 564,640
leaves, with the worker then parsing that Newick again. Now the request links the stored trees and
answers, and the worker re-roots and writes the arrays directly. The trees stored are byte for byte
the same as before (checked column by column on the 564,640-leaf pair), so nothing a comparison
shows changes; the hard links keep the snapshot even if the original is deleted before the job
runs, which is the case the first audit fix is about. **The time does change**: measured on the
564,640-leaf pair at Table 24's clade, the old request plus the worker's ingest took 9.5 s and the
new worker step 4.8 s, about 4.7 s less end to end. So Table 24's PhyloDelta column, measured on
v0.3.0, is now an upper bound by a few seconds at the top rungs, until the next campaign re-measures
it.

**Not used: the library's own re-rooting.** `rerootTree` and `TreeViewer.reroot` re-root a tree the
browser holds, which the comparison view never does — it holds a slice — so the view does not use
them, and they remain for consumers that hold whole trees.

## 57. Waiting looks like waiting; a re-root pauses the view

**Daniel's call, reversing one line of §56.** While a re-root built, the original stayed fully usable
and the only sign was a chip in the top bar ("Re-rooting …: computing"); then both panels swapped at
once. In use that read as nothing happening, and anything explored meanwhile was thrown away when
the new comparison opened at its root. Now, from the request until the new comparison opens or the
build fails:

* both panels sit behind a veil with a spinner and the same words as the chip ("Re-rooting <tree>:
  computing…"), as a `role="status"`;
* the comparison view (panels, search) and the top bar's View options and Export carry the HTML
  `inert` attribute: no click, wheel, drag, right-click, focus or key reaches them. The top bar's
  paused controls are dimmed, so they look as unusable as they are. One attribute
  rather than a disabled flag threaded into every control, so a control added later is covered;
* **Back** and "Back to the previous rooting" stay usable. Leaving is not exploring, and §56's path
  for it holds: a build that ends while another comparison is open offers "Open" in the chip.

A failure lifts the veil and the chip says why, as before. Everything else in §56 stands: the
original is untouched until the new one is ready, and the header shows before and after.

**Every field that waits on the server says so, in one look:** a shimmer bar (`.skeleton`) where a
value will be, a spinner beside words, both still under `prefers-reduced-motion`.

* A panel's **first** slice fills the panel ("Loading tree…"). A later slice (expand, back) keeps
  the tree drawn and puts a spinner in the corner note: a full veil on every click would flash.
* "showing N of M leaves" is a shimmer bar until the first slice.
* The header's metric reads its name and a shimmer bar while the summary is fetched. That needed
  the summary's two absences told apart: `undefined` while fetching, `null` when there is none.
  Before, both were `null`, so a failed fetch and a slow one looked alike.
* The typing legend shows three placeholder swatches until its first data, and keeps the swatches
  it has, with "updating…", after that.
* **An upload waits the same way.** The form is inert and dimmed from "Upload and compare" until
  the comparison opens or fails: an edit then would change nothing that was sent. A spinner names
  the stage (`uploadStage`): uploading the trees, queued for a worker, computing, opening. A
  comparison still pending or running in the list has a spinner beside its status. A failure
  un-pauses the form with the reason, as before.

**Absent data still looks absent** (CLAUDE.md): a placeholder stands only for something on its way.
A side whose slice failed shows its error and no shimmer; a summary that failed shows nothing.

## 58. View options headings renamed; the guide's videos re-recorded

**Three headings in View options say what they set** (Daniel's call):

* "Draw the trees as" → **Tree layout**;
* "Open clades" (§55.1) → **Navigation order**;
* "Siblings" (§55.3) → **Tree order**. Its note loses "Only the drawing changes".

The options, their values and the URL keys are unchanged. §55 keeps the old names as they were
when it was written.

**The guide's videos were re-recorded on v0.3** (§55–§57), against the demo comparison
(vibrio NJ vs UPGMA, by RF):

* 01 (upload) and 07 (isolate data) were recorded by hand in Safari. They were cropped to the page
  and given the recorder's captions, rendered in its own style and overlaid by ffmpeg, because
  that ffmpeg has no `drawtext`. They are 1280×680, the others 1280×800.
* `record_docs_videos.mjs` recorded the rest, with these changes:
  * 03 shows the fit button;
  * 06 adds Wedge size, Navigation order and Tree order;
  * a new **09-reroot** shows re-rooting leaf 5723 of the UPGMA tree: the dialog, the paused view,
    then RF 13,628 beside 13,650;
  * remove moves from 09 to **10**, since it deletes what re-root creates. The guide's sections
    follow the videos: re-rooting moves out of "Navigate a tree" into its own section 9, §3
    keeps a one-line pointer to it, and "Remove a comparison" becomes section 10. It removes every
    comparison but the demo, which here means the 01 upload and 09's re-rooted comparison.
    Removing the re-rooted one clears the demo's "superseded" mark;
  * the picks in 02 and 06 became exact, because the demo is now listed once per metric (§52) and
    two options read "Logarithmic". Strict mode had refused the old ones.
* **The guide shows animated WebPs, linked to the MP4s.** GitHub plays no video inside a Markdown
  page. A relative `<video>` is stripped, and a picture linked to an MP4 only opens the file
  elsewhere, so a reader of the guide never saw a video play. An animated image plays in place,
  on GitHub and in any viewer.
  * WebP rather than GIF: GIF's 256 colours band the gradients, and at the same settings it is
    3.2× larger. Measured with ffmpeg's palette GIF: 04-search is 1.21 MB as GIF and 0.37 MB as
    WebP; 03-navigate is 3.09 MB and 0.97 MB. As GIFs, both would be over the 1 MB limit.
  * `harness/docs_webp.py` makes each one at 960 px and 6 fps, enough to read the captions. It
    lowers the quality until the file fits the 1 MB pre-commit limit; all ten fit at the first
    step (quality 40, 0.26–0.97 MB). It uses Pillow because Homebrew's ffmpeg has no WebP
    encoder.
  * The recorder calls it after each MP4. The PNG stills with a drawn play button are gone,
    because nothing showed them any more.
* `docs/videos/` had never been committed. A local `.git/info/exclude` line ignored it, so the
  guide's links were broken on GitHub. The line is removed.
* The recorder now runs Playwright's own Chromium. A video measures nothing, so the pinned system
  Chrome of `browser.mjs` (§34) buys nothing here, and it is not installed everywhere.

## References and provenance

Where every algorithm and every implementation came from. Bibliographic details are taken from the
reference list of Branco et al. (2024) where it cites them, and verified against Crossref
otherwise — none is quoted from memory.

### Algorithms implemented or planned

| what | source | used here |
|---|---|---|
| **Robinson-Foulds distance** | Robinson, D.F.; Foulds, L.R. *Comparison of phylogenetic trees.* Math. Biosci. **1981**, 53, 131–147 | the metric itself (§3) |
| **Weighted RF (wRF)** | Robinson, D.F.; Foulds, L.R. *Comparison of weighted labelled trees.* Combinatorial Mathematics VI, Springer **1979**, 748, 119–126 | not implemented here; TreeDiff's variant used for cross-checking (§2.3) |
| **Linear-time RF** | Day, W.H. *Optimal algorithms for comparing trees with labeled leaves.* J. Classif. **1985**, 2, 7–28 | the interval/cluster test used as an independent cross-check in `_shared_by_day` (§3.2) |
| **RF over succinct representations** | Branco, A.P.; Vaz, C.; Francisco, A.P. *Computing RF Tree Distance over Succinct Representations.* Algorithms **2024**, 17, 15. doi:10.3390/a17010015 | **the reference this backend follows** — node identity, interval encoding, the LCA formulation (§1.10) |
| **Triplet distance** | Critchlow, D.E.; Pearl, D.K.; Qian, C. *The triples distance for rooted bifurcating phylogenetic trees.* Syst. Biol. **1996**, 45, 323–334 | planned second metric (§9.4) |
| **Triplet/quartet, arbitrary degree** | Brodal, G.S.; Fagerberg, R.; Mailund, T.; et al. *Efficient Algorithms for Computing the Triplet and Quartet Distance Between Trees of Arbitrary Degree.* SODA **2013**. doi:10.1137/1.9781611973105.130 | the algorithm behind tqDist, and most likely behind TreeDiff's `trip_sht` |
| **Quartet distance** | Estabrook, G.F.; McMorris, F.; Meacham, C.A. *Comparison of undirected phylogenetic trees based on subtrees of four evolutionary units.* Syst. Zool. **1985**, 34, 193–200 | candidate metric (§9.4) |
| **Geodesic distance (BHV space)** | Billera, L.J.; Holmes, S.P.; Vogtmann, K. *Geometry of the space of phylogenetic trees.* Adv. Appl. Math. **2001**, 27, 733–767 — exact algorithm: Kupczok, A.; von Haeseler, A.; Klaere, S. J. Comput. Biol. **2008**, 15, 577–591 | candidate metric; scalar only (§9.3) |
| **Succinct trees / balanced parentheses** | Navarro, G. *Compact Data Structures: A Practical Approach.* CUP **2016**; Navarro, G.; Sadakane, K. *Fully Functional Static and Dynamic Succinct Trees.* ACM Trans. Algorithms **2014**, 10, 1–39 | the representation the native core targets (§2.1) |
| **Best corresponding node and its similarity** | **the reference for the measure** — Munzner, T.; Guimbretière, F.; Tasiran, S.; Zhang, L.; Zhou, Y. *TreeJuxtaposer: Scalable Tree Comparison using Focus+Context with Guaranteed Visibility.* ACM Trans. Graph. **2003**, 22(3), 453–462 (SIGGRAPH 2003). doi:10.1145/882262.882291. §3 defines the similarity of two nodes as \|L(A) ∩ L(B)\| / \|L(A) ∪ L(B)\| over their leaf sets (the Jaccard index, which it takes from Broder's document resemblance) and a node's BCN as the node of the other tree maximising it, ties broken arbitrarily | the similarity gradient and the counterpart (§3, §9.1) |
| **Jaccard gradient + best corresponding node, in a browser** | **the approach is Phylo.io's, adopted here** — Robinson, Dylus & Dessimoz (2016), implementation in `phylo-io/src/worker_bcn.js`. The paper attributes the score to TreeJuxtaposer (and to Bremm et al. 2011, *Interactive visual comparison of multiple trees*, IEEE VAST, 31–40) and gives no formula; the code is exact Jaccard over 10 MinHash/LSH candidates. What differs here is exactness and placement, not the idea (see below) | the similarity gradient (§9.1) |

### Implementations used

| software | role here | origin | licence |
|---|---|---|---|
| **TreeDiff** | **conformance oracle**, run as an external process. Source study in §Next; **not linked**. **Pinned** to commit `1fa132a` (2024-01-14) in `native/build_treediff.sh`, the version every measurement used; its vendored sdsl-lite is a submodule, pinned with it | `github.com/pedroparedesbranco/TreeDiff` — the reference implementation of Branco et al. (2024) | **GPL-3.0** |
| `rf_postorder`, `rf_nextsibling` | the two oracle binaries actually used | TreeDiff | GPL-3.0 |
| `rf_day` | **rejected** as an oracle — returns 11,831 comparing a tree with itself (§2.5) | TreeDiff | GPL-3.0 |
| `trip_treediff`, `trip_sht` | triplet distance (§9.4); `trip_sht_nodes`, patched here to write its per-node counts, is the `triplet` metric's program (§54) | TreeDiff | GPL-3.0 |
| **sdsl-lite** (original) | what TreeDiff vendors; needed three patches to build (§2.2) | Gog, S.; Beller, T.; Moffat, A.; Petri, M. *From Theory to Practice: Plug and Play with Succinct Data Structures.* SEA **2014**. `github.com/simongog/sdsl-lite` | **GPL-3.0** |
| **sdsl-lite v3** | **the library the native core will build against** (§Next) | `github.com/xxsds/sdsl-lite`, actively maintained | **BSD-3-Clause** |
| **tqDist** | candidate for quartet distance | Sand, A.; Holt, M.K.; Johansen, J.; et al. *tqDist: a library for computing the quartet and triplet distances between binary or general trees.* Bioinformatics **2014**. doi:10.1093/bioinformatics/btu157 | to verify before use |
| **GTP** / R `distory` | candidate for geodesic distance; natural `subprocess` metrics (§9.2) | GTP implements Owen & Provan; `distory` is on CRAN | to verify before use |
| **rspr** | the `spr` metric, run as a separate program (§53). Pinned to commit `4530e11` (v1.3.1) in `native/build_rspr.sh` | `github.com/cwhidden/rspr`, by C. Whidden | **GPL-3.0** |
| **Phylo.io** | the comparison target this project measures against | Robinson, O.; Dylus, D.; Dessimoz, C. *Phylo.io: Interactive Viewing and Comparison of Large Phylogenetic Trees on the Web.* Mol. Biol. Evol. **2016**. doi:10.1093/molbev/msw080 | — |
| `phylodiff` | examined and **rejected** — its RF is incorrect (see *Corrections*) | — | — |

### Data

| dataset | origin |
|---|---|
| vibrio / clostridium trees and isolate metadata | **EnteroBase** — Zhou, Z.; Alikhan, N.F.; Mohamed, K.; et al. *The EnteroBase user's guide…* Genome Res. **2020**, 30, 138–152 |
| goeBURST trees (out of scope, §1.8) | Francisco, A.P.; Bugalho, M.; Ramirez, M.; Carriço, J.A. *Global optimal eBURST analysis of multilocus typing data using a graphic matroid approach.* BMC Bioinform. **2009**, 10, 152 |

### What is adopted from Phylo.io, and what is not

Recorded precisely because the distinction belongs in a contributions chapter and overclaiming there
is a real error. **The per-clade similarity used in this project is Phylo.io's approach**: score each
clade by the maximum Jaccard overlap of its leaf set against clades of the other tree, and colour by
that score. This was taken from Phylo.io, not arrived at independently. **The measure is not
Phylo.io's own**: TreeJuxtaposer (Munzner et al. 2003, §3) defines both the score and the best
corresponding node, and the Phylo.io paper cites it for them. Cite TreeJuxtaposer for the measure
and Phylo.io for the browser approach this project is measured against.

Their implementation, `phylo-io/src/worker_bcn.js:89-135`:

    var matches = target_forest.query(node.min_hash, 10)   // MinHash/LSH -> 10 candidates
    var inter   = Array.from(r).filter(x => l.has(x)).length
    var union   = [...new Set([...l, ...r])].length
    var jj      = inter / union
    if (jj > max_jacc) { max_jacc = jj; BCN = e }

What is contributed here is not the measure but **how and where it is computed**:

| | Phylo.io | here |
|---|---|---|
| candidate set | **approximate** — MinHash/LSH retrieval of the 10 nearest | **exact** — every clade of the other tree is evaluated |
| method | JavaScript `Set` intersection per candidate | two binary searches over a contiguous leaf range, vectorised (§3.3) |
| when | in the browser, at view time, in a worker | **once, offline**, at precompute |
| result | held in the page | stored positionally and served sliced (§3.6, §5.1) |

The approximation is not a defect on their part — it is forced by doing the search in a browser
while the user waits, and MinHash is a reasonable answer to that. It is exactly the constraint this
project removes by moving the work offline, which is the same argument as §4.1 for topology: the
browser should not be doing this at all.

The empirical work behind the exact search is also this project's: the measurement that the cheap
LCA-ratio shortcut understates similarity on **653 clades** where it reports below 0.1 and the true
best match exceeds 0.5 (§3.3). That is the evidence that an exact search is worth its 12.6 s, and
it is the kind of claim only an offline implementation can afford to test.

#### A measurement this makes available, not yet taken

Because the search here is **exact**, it is ground truth for the same measure computed
approximately. That makes a question answerable that Phylo.io cannot answer about itself: **how
often does MinHash/LSH retrieval of ten candidates miss the true best corresponding node, and by how
much?** Every clade where their score is lower than ours is a case where the approximation cost
accuracy, and the gap is quantifiable per clade.

This is the same shape of measurement as the LCA-ratio comparison in §3.3 — cheap estimator against
exact answer, on real data — and it would be a result in its own right rather than a benchmark: not
"ours is faster" but "here is what that approximation costs, measured".

**Three cautions before running it**, since a careless version would attribute differences to the
wrong cause:

* **Leaf-set handling differs.** Phylo.io filters leaves with an `is_leaf` test on a `"|__|"`
  separator in the label; this project reconciles the two leaf sets explicitly and reports what was
  dropped (§3.1). Any comparison must confirm both are scoring the same clades over the same taxa,
  or the missing ST 211 alone will produce spurious disagreement.
* **A lower score is not necessarily an LSH miss.** It could equally be a difference in how
  unmatched leaves are treated. The two causes have to be separated before anything is claimed.
* **Their score is stored per node as `elementS[target_uid]`** (`worker_bcn.js`), so extracting it
  means driving the application rather than reading a file. The harness for that already exists:
  `code/bench/` drives both applications headlessly with CDP instrumentation, and is parked
  (§Deferred) rather than absent.

Worth doing only once the new frontend exists, since that is when a like-for-like comparison becomes
meaningful at all (see *Corrections*, on the earlier premature comparison).

### Licensing position

This repository is **MIT**. TreeDiff and the original sdsl-lite are **GPL-3.0**; linking either into
a distributed work makes the combined work GPL-3.0. The position taken (§Next):

* **TreeDiff is used only as a separate process** — a conformance oracle invoked by the test suite
  and by `native/build_treediff.sh`. Running a program creates no combined work and no obligation.
* **No GPL-3.0 source is vendored or linked.** The native core builds against **sdsl-lite v3
  (BSD-3-Clause)**, and the ~10 tree operations TreeDiff added to sdsl's header are reimplemented
  here from stock primitives rather than copied.

This is a deliberate, recorded choice, not an oversight. The alternative — relicensing the backend
GPL-3.0 and vendoring directly — is less work and may suit a PHYLOViZ merge better; it was not taken
because it forecloses options for a few hours' saving.

---

## Corrections — things that turned out not to be true

Recorded because they changed the design, and because the reasoning that produced them was
plausible enough to be worth warning against.

**A depth-based chunking cache.** An earlier architecture document specified fetching subtrees by
depth, `maxDepth: 4, maxNodes: 500`. Measured against the real trees, depth-4 yields **7–9 nodes**.
On trees this unbalanced, depth is nearly uncorrelated with node count, so the bound that was meant
to be operative never binds. The caching strategy from that document survives; its API shape does
not.

**`performance.memory` as a memory measurement.** It reported phylo.io using 22 MiB both before *and*
after building 2,002 SVG elements. Chrome quantises the value for security and it is GC-dependent.
Memory is half the thesis claim, so it is measured through the Chrome DevTools Protocol
(`Runtime.getHeapUsage` after a forced `HeapProfiler.collectGarbage`) instead.

**An early comparison of the demo application against phylo.io.** The demo was reported as ~34×
faster. It was not: instrumentation showed it had built **91 and 13** graph nodes against phylo.io's
2,002, because an `expandCollapse.depth: 4` setting — not the node budget, which never binds (see
above) — had collapsed the tree. The two were not rendering comparable amounts of work. The
comparison is deferred until there is a frontend that uses the slicing API, which is the thing
actually worth measuring.

**`phylodiff`'s RF implementation is incorrect** — it shares one iterator across all outer
iterations, and was verified to score three identical clusters as one. It is a structural reference
only, never an oracle. Milestone 2 validates against the 200 published pairs in phylo.io's
`distance_testing.json`, cross-checked against `phangorn::RF.dist` and against `TreeDiff`, the
reference C++ implementation of the paper in §1.10 — the closest thing available to an authoritative
oracle, being by the authors of the algorithm being followed.

**Thermal drift, as an explanation for build times a factor apart.** Offered twice — in §34.8 for a
"superlinear" 2.44x and in §34.9 for a 1.7x — on the reasoning that a twenty-minute saturating run
must leave the machine hot for whatever follows. Plausible, repeated as though established, and
false. Measured directly: the same rung at 2 threads takes 262.6 s on a cold machine and **244.3 s
immediately after twenty minutes of saturation** — marginally *faster* — with no thermal or
performance warning recorded by the OS in either case. Low-power mode was off on both power
profiles.

What it actually was: **a measurement labelled "2 threads" that ran with one.**
`measure_thread_builds.py` takes the thread count as an argument, uses it to name its output file,
and never verifies it — `PHYLODELTA_THREADS` is read by the worker process, which the tool does not
start and does not interrogate. The old file matches a fresh single-threaded run to within 0.7% at
the top rung, and the discrepancy is 1.88x, which is the 2-thread speedup exactly.

Two lessons, and the second is the one worth carrying: a parameter that **describes** a run rather
than **controlling** it will eventually describe it wrongly, silently, in a file that looks
perfectly well-formed. And an explanation that is never tested is not an explanation — it is a story
that stops people looking, which is worse than admitting the number is unexplained. This one stopped
the looking for three days.

**A run reported as "COMPLETED" whose comparison had not finished.** `endurance.mjs` printed
`70,580 COMPLETED in 675s`. That was 75 s of paint and the page's own 600 s wait running out, and the
same record says `compareComplete: false`. The runner's `ok` means `load()` returned, not that the work
was done. Table 4 now reads the field that says so (§34.21).

**"phylo.io's cross-tree jump does not work."** Too strong, and asserted from one page load per
rung. It fails in *most* loads, not all, so reporting nine loads as "always" was reading n=1 as a
rate. The frequency was invented. Measured properly at 1 load in 16 across two versions, and the
write-up now says "only sometimes". The correction carried its own error, that the outcome is fixed
per load: the campaign's one working load succeeded on 3 of 15 attempts (§34.14).

The lesson is the one already written at the top of this file, met again: an assertion should encode
the promise being made. "Every attempt failed" was true of what was run and false as a claim about
the tool.

**"There is no cache."** Said twice, about code that was present, exported and tested. The first
answer rested on a `grep` whose `--include=*.ts` zsh had expanded and failed on — the shell's error
was read as "no matches found", which is what it literally says. The second narrowed the claim to the
frontend and asserted the only caches were the server's three in `registry_pairs`. Both wrong:
`lib/src/performance/cache_manager.ts` existed throughout, with 17 tests. What was true, and is the
actual finding, is that **nothing constructed one** (§35). A failed search reports the same shape as
an empty one, and a quoted error is not a result.

**Two sections were numbered 32.** "An unrooted NJ tree is resolved at the root" and "Measured
against Phylo.io" both claimed it, so `§32` in `normalise.py` and `§34.8` in `make_tables.py` pointed
into the same number meaning different things. The comparison section is now 34. This matters more
than tidiness: the deferred comment-stripping pass is supposed to be made safe *by* these pointers,
and an ambiguous pointer makes it less safe than no pointer.

**"`triplet` fails above 10,000 leaves."** It does not; it succeeds at all ten rungs, up to
1,129,279 nodes. The claim came from running `trip_sht` by hand on the **raw generated ladder files**,
where it hits an sdsl assertion at 17,645 and returns silently empty above that. The server never
feeds it those: it writes the *reconciled, re-canonicalised* trees, restricted to the shared leaf set,
and on those the binary is fine. Stripping branch lengths by hand was not enough to reproduce the
working case either — the difference is the canonicalisation, not the lengths. A tool tested on
different input from the one the system gives it has not been tested.

Worth keeping as a smaller finding: the TreeDiff binaries **are** sensitive to input form, and fail
silently rather than loudly when they cannot cope — empty stdout, no error, exit 0. The manifest's
`required: true` is what turns that into a refusal, which is the only reason it would not have become
a missing column with no explanation.

**`rf-treediff`'s output pattern was unanchored.** `Robinson Foulds distance is:\s*(…)` also matches
`Weighted Robinson Foulds distance is:`, which is what `rf_postorder` prints as soon as its input
carries branch lengths — from 17,645 leaves up in the generated ladder. The server writes that
metric's input without lengths, so it never fired; but had it, a weighted distance of 1.23e+06 would
have been recorded as this pair's RF beside a built-in `rf` of 6,825, with nothing saying which was
wrong. Anchored to the line start, with a test that asserts the weighted line is refused.

### The jump "fails in most page loads" was a sampling error (v0.3.0)

§34.14 and Table 15's note said Phylo.io 2.2.5's "Highlight BCN" fails in most page loads and is
intermittent within one. The supervisor's own use found otherwise: it works, except when the
clade's best corresponding node is the **root of the other tree**. Then `elementBCN` points at a
detached copy of the root, `getHierarchyNodeFromModelNode` returns null, and the action throws
`Cannot read properties of null (reading '_children')`. On the 1,000-leaf pruned vibrio pair the
clades that fail are among the largest, and every other clade tried works, in every load. How many
fail varies between loads, because phylo.io's comparison is not deterministic (§34.4): the v0.3.0
campaign found 22, 22, 1, 22 and 22 at 1,000 leaves (Table 15's note). It was first reported here
as the eight largest, 922 to 997 leaves, from fewer loads.

**Why the harness got it wrong.** `navigation.html` offered candidates largest first, and the probe
took the first fifteen with a counterpart. On these rungs the largest clades are exactly those whose
counterpart is the root, so every jump measured was the one failing case, and the few successes
that crept in at the end of the list read as intermittency. The assertion encoded the last
observation rather than the promise — the lesson this project keeps relearning.

**Fixed** in the harness, not the finding: candidates are taken across sizes, one power-of-two
size class at a time; the jump is timed only on clades whose counterpart is not the root; and every
clade whose counterpart is the root is counted and tried separately, so "it throws there" is an
observation in each load rather than an inference (§34.24). Table 15 and its note are regenerated
by the v0.3.0 campaign, and the claim of failure in most loads is removed from them.
