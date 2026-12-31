# Design record

The decisions behind **the whole project** as it stands: the rendering library (`code/lib`), the
backend (`code/server`) and the frontend (`code/web`). Each one says what was decided, the
alternatives that were weighed, and why this one, with the measurement that settled it where there
is one.

One file rather than three, because the decisions do not divide that way. Where the slicing budget
is set is a question about the browser's drawing rate and the server's summariser at once; whether
the export belongs to the library or the app is a question about what the library is *for*.

It is organised by part of the system, not by when things were built:

| part | sections |
|---|---|
| The problem and the architecture | §1–§2 |
| Trees: identity, parsing, storage | §3–§5 |
| Comparing two trees | §6–§10 |
| Serving | §11–§16 |
| The multi-user service | §17–§23 |
| The library | §24 |
| The frontend | §25–§28 |
| Deployment and checks | §29–§30 |

The measurements of the finished system against Phylo.io are in `code/bench/results/TABLES.md`,
generated from the raw results by `code/bench/harness/make_tables.py`.

---

## 1. The claim, and the shape it forces

**The claim is client-side.** What is measured is the time and memory a *browser* spends presenting
and navigating a comparison of two large phylogenetic trees, and how that scales towards 500,000+
leaves (~1M nodes). Leaves are the unit of the data (a leaf is a taxon, an internal node an inferred
branch point); nodes are noted alongside because rendering cost is paid per node. Backend
computation time and memory are **not** the claim, though they are measured and reported.

**Consequence.** If the expensive work does not have to be fast, it should not be on the request
path at all. It is computed once, offline, and stored in a form that makes serving trivial. Every
decision below follows from that.

**Why.** Existing tools pay both costs in the browser before the first frame. Phylo.io loads the
complete tree into the page (945 ms parsing the 17,646-leaf vibrio UPGMA tree, against 48 ms for the
same file in this project's library), and its comparison step is worse than linear: `build_table`
implements Day's (1985) linear-time construction and the matching loop that follows discards it,
giving roughly O(n² log n), on the main thread.

---

## 2. Architecture: a module that owns its storage

### 2.1 Offline computation, online slicing

The work splits by how often it runs:

| | runs | where |
|---|---|---|
| parsing, canonicalising, storing a tree | once per upload | the worker |
| reconciliation, correspondence, metrics | once per comparison | the worker |
| slicing, gathering values, isolate compositions | every request | the API, from memory-mapped files |

A request never parses, compares or searches a whole tree. Its cost is the size of its answer.

### 2.2 The API is the only integration point

**Decision.** This module owns its persistence. No other module reads its files; the FastAPI is the
contract. Storage is therefore an implementation choice, revisable without coordination.

**Why.** PHYLOViZ 3.0 requires its modules to be decoupleable, and integration with it is through a
well-defined API. A shared schema is a worse coupling than an API: invisible, unowned, and it stops
either side deploying on its own (*database-per-service*). A database engine is then an operational
convenience, not an architectural requirement.

**Evidence that the seam holds.** Two structurally different tree stores (§5.2) sit behind one
reader interface; the summariser needs four methods (`subtree_end_of`, `leaf_count_of`,
`branch_len_of`, `label`), and the API, the summariser and every endpoint produce byte-identical
slices from either.

### 2.3 A database for what is relational, flat files for the arrays

| data | shape | where |
|---|---|---|
| tree topology, correspondence, metric columns | flat arrays, read as contiguous ranges | memory-mapped files |
| ownership, comparisons, job state | small, relational, written concurrently | the database (§17) |
| isolate metadata | rows filtered across facets | a dictionary-encoded column store (§15) |

A slice of six columns is a `memcpy` from an mmap; in SQL it would be a query to plan, execute and
serialise, and as `bytea` a filesystem with extra steps.

### 2.4 Every store carries a format version

Each store writes a `FORMAT_VERSION`, and a reader refuses a mismatch rather than misreading old
bytes, naming the command that rebuilds it. The same rule applies to metric results (§8.8).

### 2.5 The API is versioned by path

Routes live under `/api/v1`. A path segment rather than a header, because whoever integrates this
reads logs and runs `curl`, and `/v1` and `/v2` can then run side by side through a migration. The
policy is stated in the OpenAPI description:

* **not breaking**: a new endpoint, field, metric or per-node column. Metric outputs are *declared*
  (§8) rather than fixed so that adding one is additive by construction;
* **breaking**: removing or renaming a field, changing what one means, and above all **changing what
  a node id denotes**. `id` is the join key across topology, comparison values and isolate
  compositions, so a client holding ids across such a change would silently misalign.

`/health` reports `api_version`, the contract's version, beside the release `version` (§30.1).

---

## 3. Node identity and the tree layout

### 3.1 A node is its pre-order index

**Decision.** A node is identified by its position in a pre-order walk of the stored tree: a plain
integer. Every column is indexed by it, and it is what appears on the wire.

**Alternatives.** A key derived from clade membership (a hash or join of the leaf labels beneath
the node), which the library offers as `keyByClade` and which is comparable across trees without a
mapping.

**Why.** Clade keys are large and wrong for what is displayed. The vibrio root's `keyByClade` string
alone is 93 KB, and the client never shows a full tree: it shows a pruned summary, and a key derived
from membership changes when the clade is pruned. Cross-tree matching is a separate concern and gets
an explicit correspondence (§7). An integer is O(1) to produce and 4 bytes to send.

### 3.2 Pre-order plus an interval: one structure, two jobs

**Decision.** Beside `parent`, each node stores `subtree_end`, the exclusive end of the index range
its descendants occupy. The subtree rooted at `i` is exactly `[i, subtree_end[i])` in every column.

**Why.** The same layout answers two questions that would otherwise need two representations:

* **serving a subtree is a contiguous range** of each column: no traversal, no descendant index;
* **Robinson-Foulds is linear**: the interval *is* the cluster, the leaves under `i` being the leaf
  entries of that range. This is the structure Day (1985) builds to bring RF to linear time.

The comparison index and the serving index are the same bytes on disk. Asserted by
`test_subtree_is_a_contiguous_range` and `test_leaf_count_equals_leaves_in_range` against an
independent parent-chain walk.

### 3.3 Payloads are positional, never keyed

**Decision.** Parallel arrays in one agreed order. Topology and comparison values for the same slice
align index for index; there are no `{node_key: value}` objects on the wire.

**Why.** Alignment removes the key, and runs of similar floats compress far better than
high-entropy strings: on 17,645 values, 41 KB gzipped positional against 236 KB keyed. The usual
argument for keys, robustness to reordering, is weak here because the order is the identity.

### 3.4 Unsigned sentinels are translated at the boundary

`parent` and `corresponds` are unsigned, so the root's "no parent" and "no counterpart" are
`0xFFFFFFFF`, which reads as a valid id four billion nodes in. Bounds are written `0 <= x < n_nodes`,
never `x < 0`, and the API translates the sentinel to `null` (§12.3). Anything reading these columns
directly must translate first.

---

## 4. Parsing and the canonical form

### 4.1 A native parser, with a Python one behind it

**Decision.** Newick is parsed in one pass, directly into flat arrays, by a C++ parser
(`native/src/newick.hpp`) loaded through the optional extension, and by an iterative Python parser
(`trees/newick.py`) when the extension is absent. Both use an explicit stack.

**Alternatives.** `ete3` and `Bio.Phylo`, which build a Python object per node (the per-node cost
being designed out); recursive descent; TreeDiff's parser.

**Why.**

* **Iterative, because recursion is unsafe here.** The real trees are 443 (vibrio UPGMA) and 604
  (clostridium UPGMA) levels deep where a balanced tree would be ~15. `test_deep_tree_does_not_recurse`
  parses a 20,000-level caterpillar.
* **Native, because it is 17–19× faster**: 5–8 ms against 85–136 ms on the real trees.
* **Written new rather than taken from TreeDiff.** TreeDiff's parser takes a `FILE*`, discards every
  label, is structurally a two-tree routine, grows its bit vector one parenthesis at a time
  (O(n²)), and does not skip whitespace, so a pretty-printed Newick parses wrongly and silently.
  This one takes a string, keeps labels and branch lengths, parses one tree, reserves once, skips
  whitespace and trims unquoted labels, and turns a malformed branch length into NaN rather than
  aborting.
* **Correctness by agreement.** The two parsers are checked column for column (`parent`,
  `subtree_end`, `depth`, `leaf_count`, `branch_len` including which entries are NaN, and labels) on
  the real trees and on constructed cases where implementations differ: quoted labels, doubled-quote
  escapes, absent lengths, whitespace, pretty-printing.

### 4.2 The extension is optional

`trees/native.py` loads the extension **by path** if present and returns `None` if not; every caller
falls back to Python, and a stale extension built for another interpreter is ignored rather than
taking the process down. Every native component has a Python counterpart, so the backend runs from
`uv sync` alone on a machine with no compiler, and the test suite passes both ways (the
native-specific tests skip). The deployment image builds the extension, and the container smoke test
refuses a worker that has not loaded it (§30.3).

### 4.3 The store holds a rooted binary tree

The store's contract to the rest of the backend is a rooted binary tree, `n_nodes == 2·n_leaves − 1`,
asserted at ingest by `assert_rooted_binary`. Four rules get real files there:

* **Unary nodes are suppressed.** An internal node with one child is removed and its branch length
  added to its child's; the count is recorded as `suppressed_unary`. A unary node duplicates a
  bipartition (its cluster equals its child's), which miscounts RF and makes TreeDiff abort, and
  wastes a slice entry on a branch point that is not one. Suppression preserves every root-to-leaf
  distance. `vibrio-nj-tree.nwk` is written `(X);`, a root with one child.
* **A root of degree three is rooted on its longest branch.** That is how rapidNJ and most neighbour-joining tools write
  an *unrooted* tree. After unary suppression, the child on the **longest branch** stays under the
  root and the other two are joined under a new node with a zero-length branch; recorded as
  `resolved_root` in `meta.json` and `GET /trees/{id}`. Longest rather than first, so the stored tree
  does not depend on which clade the tool wrote first (NaN counts as shortest, ties go to file
  order). Midpoint rooting was rejected because it re-roots the whole tree, where this adds exactly
  one clade and keeps every root-to-leaf distance.
* **Polytomies are resolved once the uploader agrees.** Four or more children at the root, or any
  multifurcation below it, is a node whose order of splits the method could not decide. An upload
  that has them fails first, after both trees are read, with the figures per side in `polytomies` on
  the status and the question in `error`: "The left tree (a.nwk) has 9 polytomies (the largest with
  12 children). PhyloDelta compares rooted binary trees. We can resolve them with zero-length
  branches, but differences inside them are then arbitrary, and SPR, MAST and triplet distances will
  be inflated. The RF shown leaves the added clades out." `POST /comparisons/{id}/resolve-polytomies` (or `resolve_polytomies` on the
  upload) queues the same comparison again from the bundle a failed job keeps, so nothing is sent
  twice. Each polytomy's children are paired in file order, round by round, an odd one passing to the
  next round, under new nodes with zero-length branches (NaN in a tree without lengths): `k − 2`
  nodes for `k` children, about log₂ k levels deeper, every root-to-leaf distance and the leaf order
  unchanged. The counts are recorded as `polytomies`, `largest_polytomy` and `added_nodes`. The CLI
  resolves without asking. A degree-three root is not counted here: it is a rooting, not a polytomy.
* **What was added is marked.** The node a degree-three root gains and every node a polytomy is
  resolved into are clades the file never stated. Each is set in an optional `added.u8` column, sent
  as `added` in a slice and drawn grey (`ADDED_COLOR`), and the gradient leaves it out. The web app
  says why above the trees and in the exported report, one line per tree. The mark is on the branch
  above a node, so a re-root moves it with the branch lengths: seen from the new root an invented
  split can be the complement of a real clade, and the old root's two edges become one branch,
  invented only if both were. A re-rooted tree is read back already binary, so what the file had is
  carried from the stored original; on the re-rooted side `resolved_root` is cleared and
  `added_nodes` counted again from what is drawn.
* **What was added is not counted as a difference.** `rf` stays the distance between the two binary
  trees, as TreeDiff computes it. When a tree has added nodes the RF metric also reports
  `rf_in_files`, over the clades the two files state, and the header shows that one: it is the RF of
  the trees as written, so it does not change with the order of a polytomy's children. A clade that
  matches only an added node is not shared. Added nodes score nothing in `order=difference` (§13), or
  a large polytomy would take the whole budget. SPR, MAST and triplet are computed on the binary
  trees and have no such correction.

The stored pre-order indices are therefore **this store's canonical form, not offsets into the
source file**, which is coherent because identity is defined in the store (§3.1).

A consequence worth knowing: rooted RF between two NJ trees measures their rootings as well as their
topologies. An unrooted metric would not, and is the one to add if NJ pairs become the main use.

### 4.4 The depth column is 16-bit, and overflow is refused

`depth` is `uint16`. A tree deeper than 65,535 levels is refused by name by both parsers and by
re-rooting (§22), which can make a tree deeper than it was. Wrapping silently would give the
correspondence search wrong ancestors.

### 4.5 goeBURST forests are out of scope

The catalogue matches `*-{upgma,nj}-tree.nwk` only. goeBURST produces minimum-spanning **forests**:
multi-root, with data on internal nodes, so neither the RF bipartition model nor rooted-subtree
slicing applies. The goeBURST files stay in the test
datasets so that skipping them stays tested.

---

## 5. Tree storage

### 5.1 Memory-mapped columns

**Decision.** One directory per tree, one flat binary file per column (`parent.uint32`,
`subtree_end.uint32`, `depth.uint16`, `leaf_count.uint32`, `branch_len.float32`), a length-prefixed
label blob and a JSON header, read with `np.memmap`.

**Alternatives.** Parquet, HDF5, SQLite, JSON.

**Why.** The access pattern is fixed by §3.2: a contiguous range per column, which a flat
memory-mapped array does perfectly with no dependency. Parquet's row groups and compression work
against random range access; HDF5 adds a large native dependency for the same result; a relational
store would index rows already addressed by position. Nothing is deserialised at start-up and nothing
held in the process heap between requests: the kernel's page cache does the caching, shared across
workers, and a 200-node slice of a 56k-node tree pages in roughly 200 nodes of each column. A reader
in any other language is an `mmap` and a dtype. Measured: 24.7 B/node.

### 5.2 The succinct store, behind the same interface

**Decision.** A second store holds topology as the balanced-parentheses bit vector of Branco, Vaz &
Francisco (2024) (`trees/succinct_store.py`, `native/src/bp_tree.hpp`), with labels and branch
lengths as ordinary columns beside it. It answers the same per-node questions as the columnar store,
and the summariser asks per node (`subtree_end_of(i)`, `leaf_count_of(i)`, `branch_len_of(i)`)
rather than taking whole arrays, so either store serves, without decompressing a tree to serve a few
hundred nodes of it. Ingest writes the columnar store; the succinct one is the paper's representation,
verified equivalent and ready to substitute.

**Evidence.**

* Slices are identical field for field at budgets 1 to 2,000, from the root and from a wedge, on all
  three real trees.
* **~2.2× smaller** like-for-like (377 KB against 851 KB for vibrio), because labels and branch
  lengths must be served either way. Topology alone is 41× smaller, which is the wrong number to
  quote. Narrowing labels to `u32` sequence-type ids would make it ~3.9×; not done, since labels are
  arbitrary strings for uploads.
* Slice latency is unchanged (6.7 ms against 7.5 ms at budget 500): a slice touches a few hundred
  nodes, and `O(log n)` primitives cost tens of microseconds there.

**Implementation choices.**

* **sdsl-lite v3** (`xxsds/sdsl-lite`, BSD-3-Clause, header-only): one `clang++` invocation
  (`native/build.sh`), where the GPL-3.0 original TreeDiff vendors needs five patches to build. The
  ~10 operations TreeDiff added to sdsl's header (`preorder`/`select`, `cluster_size`, `is_leaf`,
  `num_leaves`, `lca`, …) are reimplemented from stock v3 primitives, not copied, and checked against
  the columnar store on every node of the three real trees.
* `num_leaves` passes `find_close(i) + 1`: a leaf is the pattern `10`, and sdsl's rank counts
  patterns wholly before its argument.
* Only the bit vector is serialised. Rank and select support are derived (~1 ms to rebuild for 35k
  nodes), so storing them would be storing a cache.
* `BpTree` writes all four copy/move operations and re-aims the supports with `set_vector`. sdsl's
  supports hold a pointer to their bit vector, and the implicit copy leaves them pointing at a
  destroyed object.

### 5.3 Relationship to the reference algorithm

The preparation of trees follows **Branco, Vaz & Francisco, "Computing RF Tree Distance over
Succinct Representations", *Algorithms* 2024, 17, 15** (reference implementation TreeDiff). On every
point that bears on correctness the store is the same:

| paper | here |
|---|---|
| each node mapped to its pre-order index | node identity (§3.1) |
| a cluster's descendants lie between its parentheses | `[i, subtree_end[i])` (§3.2) |
| `NumLeaves` | the `leaf_count` column |
| per-node weight vector for wRF | `branch_len` |
| `CodeMap`, tree-1 index to tree-2 index from a label hash | the leaf maps of reconciliation (§6.2) |

The columnar store is the *materialised* form of the same model: `subtree_end[i]` is
`PreOrderMap(FindClose(p))` and `leaf_count[i]` is `NumLeaves`, computed once at ingest. The paper
optimises for space because it prints a number and exits; this store must also serve arbitrary
subtrees to a browser. The paper's RF formula uses the internal-node count as a proxy for the number
of non-singleton clusters, which is valid only if no two nodes share a cluster, so unary suppression
(§4.3) is a precondition of the algorithm, not tidying. TreeDiff's pre-order indexes are **1-based**
and this store's 0-based; every index crossing that boundary is offset.

---

## 6. Comparability and reconciliation

### 6.1 Any two trees sharing a label may be compared; the server discloses, it does not forbid

**Decision.** A comparison may be made of any two trees that share at least one leaf label. Each
carries the evidence for its own comparability: `same_species`, `label_match`, `shared_leaves`,
`shared_fraction`, and a `caution` when the matching is suspect. Only a pair with *no* shared label
is refused (`NotComparable`), since no clade-based metric is defined without a correspondence
between the leaves.

**Alternative.** Restrict comparisons to one species, since sequence types are numbered per species
and a vibrio ST 11 and a clostridium ST 11 are unrelated organisms.

**Why.** Whether a comparison is worth making is a judgement for the person making it; comparable
tools compare whatever two trees they are given. What the concern justifies is **disclosure**, and
the data makes it visible anyway: clostridium against vibrio overlaps on 99.1% of labels and yields
two shared clades out of 17,489, a normalised RF at its maximum.

**Species is declared, or unknown.** An uploaded tree has no filename to read a species from, so
the upload takes optional `left_species` / `right_species`. When either is absent `same_species` is
`null`, not `true`, with its own caution: reporting two undeclared trees as one species would
manufacture a reassurance nobody gave.

### 6.2 Reconciliation is explicit, reported, and refuses rather than guesses

**Decision.** Before any comparison both trees are restricted to their shared leaf labels and
re-canonicalised (pruning a leaf leaves its parent unary, so §4.3 runs again), and the dropped labels
are recorded on the comparison (`dropped_from_left`, `dropped_from_right`).

**Why.** RF is defined only over a common leaf set, and the real vibrio pair does not have one:
`vibrio-nj` lacks ST 211. Handed mismatched sets, TreeDiff neither warns nor skips: it indexes past
the end of its label map and aborts, or silently maps an unknown label to the root. Silent partial
reconciliation would be worse; this reports.

### 6.3 Values are projected back onto the stored trees

**Decision.** A comparison is computed on the reconciled trees, then projected onto the **stored**
trees' pre-order indexing before it is written. A node with no counterpart is written as NaN
similarity and `NO_CORRESPONDENCE`, never a default.

**Why.** The API serves stored trees under stored ids, and dropping one leaf shifts every index
after it. The failure would be the dangerous kind: every array well-formed, values attached to the
wrong clades. `corresponds` is translated too, since it points into the other tree's indexing. A
permanent test asserts that no leaf points at a counterpart with a different label. Metrics always
receive correspondence in **reconciled** indexing; the stored, projected form is not interchangeable
with it.

---

## 7. Clade correspondence

### 7.1 What is shown is a graded similarity, not RF's difference set

**Decision.** The per-clade encoding is continuous: the Jaccard overlap of a clade's leaf set with
its **best corresponding** clade in the other tree, `|A ∩ B| / |A ∪ B|`, with that clade's id as the
counterpart. RF supplies a headline number and an exact-match verdict, not the colour scale.

**Alternative.** Colour clades by RF membership, the literal inverse of a consensus tree.

**Why.** RF's verdict per clade is binary, and it **saturates exactly where discrimination is
needed**: one misplaced leaf invalidates every ancestor on its path. On the vibrio pair RF calls
15.6% of 2-leaf clades different, 91.4% of 101–1,000-leaf clades and 98.3% of the largest. A user
opening the comparison zoomed out would see the whole upper tree flagged. A graded measure still
separates a clade 99% intact from one that shares nothing: the top of the vibrio NJ tree is a
caterpillar whose clades score 0.9999 while RF calls every one of them different.

The measure is **TreeJuxtaposer's** (Munzner et al. 2003, §3), reached through Phylo.io; see
*References and provenance*.

### 7.2 The best match is searched, not estimated from the LCA

**Decision.** The best corresponding clade is found by an exact search over the other tree. The LCA
ratio `|A| / |B|`, which RF's pass yields for free, is not used.

**Why.** The LCA's cluster contains all of `A`, so `|A|/|B|` is only a **lower bound** on the best
match: for `A = {1,2}` under a 100-leaf LCA it says 0.02 where a descendant `{1,2,3}` scores 0.67.
Measured on the vibrio pair, on 653 clades the estimate said below 0.1 where the true best match is
above 0.5: it would render a clade more than half preserved as almost entirely lost.

### 7.3 The search: an exact pruning bound, the interval encoding, threads

* **Intersections are integer arithmetic.** A clade's leaves are a contiguous range of the leaf
  order (§3.2), so `|A ∩ C|` is the count of `A`'s leaves falling in `C`'s range.
* **An exact pruning bound.** `Jaccard ≤ min(a, c) / max(a, c)`, so once a candidate scores `best`
  only clades with size in `[a·best, a/best]` can beat it. Candidates are visited nearest-size-first,
  seeded by the LCA, and the window tightens on every improvement. It prunes what *cannot* win, and
  is asserted against an exhaustive scan written independently of both implementations. The bound is
  **inclusive**: a tie sits exactly on it.
* **Ties break on the lowest node index**, in the native and Python implementations alike, so the
  native one is a change of speed and never of behaviour. The two are bit-identical in `similarity`
  and `corresponds`.
* **Parallel.** Each source clade's search is independent, so threads pull 64-index chunks from an
  atomic counter (clade cost varies by three orders of magnitude, so equal blocks would leave most
  threads idle) with the GIL released. The thread count is `PHYLODELTA_THREADS` (0 or unset is one
  per core; a value that is not a count is refused by name). The result is **bit-identical at any
  thread count**, tested at 1, 2, 3, 8 and 16 threads.
* **C++, in-process.** `native/src/correspondence.hpp`, 13× the Python reference on the vibrio pair
  (1.3× on unrelated trees, where the bound barely prunes). Rust with `rayon` was the strongest
  alternative; C++ was kept because it was already verified, and no language changes the O(n²).

**The cost, stated.** Correspondence is O(n²) and essentially all of a build; everything else is
linear. It is paid once, offline, and memory stays linear: the search never materialises an n×n
matrix. Building trees of this size by neighbour-joining would need ~466 GiB of distance matrix at
500,000 taxa; comparing two of them needs ~1.3 GiB.

### 7.4 Correspondence is shared by every metric

**Decision.** Correspondence is a layer computed once per pair, not part of each metric. Each metric
produces its own summary and, optionally, per-clade columns, and receives the shared correspondence
as an input. A metric may also declare a correspondence of its own (§8.6).

**Why.** Jaccard overlap and "which clade corresponds to this one" are set operations over two
topologies; nothing in them is specific to RF. Left inside each metric, the expensive search would be
rewritten per metric and per language, with as many chances to disagree about what "similar" means.
With it shared, a second metric costs its own work only, and `compute-pairs --metric` (repeatable)
runs several metrics against one pass.

**No distances-only mode.** RF alone is O(n) and could skip the search. One code path is worth more
than the saving: no pair is ever half-computed, and the API never has to represent one.

### 7.5 Storage

Per pair, in the same flat memory-mapped form as the trees and indexed by the same stored pre-order
position: `similarity` (f32) and `corresponds` (u32), 8 B per node per side. A slice of a comparison
is therefore the *same contiguous range* as the slice of topology it accompanies.

---

## 8. The metric contract

### 8.1 A metric is a directory with a manifest

**Decision.** A metric is a directory under `metrics/plugins/` holding a `metric.json` and its
implementation. `registry.discover()` finds it; there is no list to register it in. Every metric
returns the same shape, so neither the API nor the frontend knows which produced a result.
Capabilities are declared, not probed: `/metrics` passes them through so a client can enable controls
without trial calls.

### 8.2 Two kinds: in-process, and any language as a program

| kind | runs | returns |
|---|---|---|
| `python` | imported in-process (`entrypoint`, `"module:function"`) | summary scalars and per-node columns; may run a program itself |
| `subprocess` | a command, trees in as Newick files, stdout parsed by declared patterns | **numbers only** |

**Why.** "Metrics addable in any language" is a requirement, and no library binds every language:
there are per-language bridges (pybind11, PyO3, jpype, rpy2, wasmtime), each a toolchain and a way to
fail on a deployment machine. A metric runs once per pair and takes seconds; process start-up is a
millisecond. So a program on a command line is not a compromise for metrics, it is the right
mechanism, and it makes "any language" true: `rf-treediff` is a manifest and nothing else, which
`test_rf_conformance.py::test_the_metric_is_configuration_only` asserts. In-process binding is reserved for this project's
own hot paths (parser, stores, correspondence), so there is one bridge to maintain.

A `subprocess` metric is coloured by the shared correspondence. One that declares per-node columns,
its own correspondence or a `categories` presentation is refused when the manifest is read, not
minutes into a build. Per-clade output is a `python` metric's.

**`include_lengths` is a correctness control.** TreeDiff infers weighted mode from the first `:` it
reads and silently computes a weighted distance, so the manifest's input spec decides whether lengths
are written.

**Programs** are a path (`${native}/treediff/treediff`), which must exist as written, or a bare name
looked up on `PATH` (`Rscript`, `java`); `resolve_program` is the one place both the runner and the
availability check ask. A `python` metric that runs a program names it under `requires`.

### 8.3 Failing loudly

A failure becomes an error, never an empty result that looks computed:

| | behaviour |
|---|---|
| program not built | listed with `available: false`, offered nowhere, named in the error |
| non-zero exit | the exit code and the tool's stderr |
| output not matching the declared pattern | fails; `required: true` turns a tool's silent empty output into a refusal |
| no output within `timeout_s` | fails rather than hanging a batch |
| a result missing, adding or mistyping a declared column | `validate_result` refuses it before anything is written |
| a metric that cannot run | raises `MetricFailed` with a reason |

### 8.4 A metric that fails does not fail the comparison

Correspondence, the expensive part, is shared by every metric. Refusing a whole comparison because one
of three metrics could not run would discard it to deliver nothing, so the comparison stays `ready`
and its `error` stays `null` (`error` means *the comparison* failed). The failure is stated instead:

* `comparisons.metric_errors`, JSON `{name: reason}` on the row, rewritten on every finish so a retry
  that succeeds clears it; a malformed value reads as no failures, so a status poll cannot 500;
* `GET /comparisons/{id}/status` carries `metrics` (what was asked for, never rewritten),
  `metrics_ready` (read from the store by `registry_pairs.available`, the same source the slicing
  routes answer from) and `metrics_failed`;
* each failed metric is listed as its own failed comparison, with its reason (§8.7).

JSON in a column, not a `metric_results` table: one or two per comparison, never queried across, and a
table would be a second place for the two to disagree.

### 8.5 Memory, checked against the deployment's budget

A metric may declare `limits.memory`, a `"module:function"` estimating the bytes a pair needs from
the two reconciled trees. The runner compares it with `PHYLODELTA_METRIC_MEMORY` before the metric
starts and declines the pair by name, with both numbers:

> declined: 40,000 shared leaves need about 3.0 GiB of memory, above this server's budget of
> 2.5 GiB for one metric (PHYLODELTA_METRIC_MEMORY)

**Why.** On Linux, running out of memory does not raise: the kernel kills the worker, the job is
reclaimed after its lease, and after three attempts the *whole comparison* fails. A budget sized to
the machine turns that into one metric declined on a comparison that is otherwise ready. A fixed
leaf count knows nothing about the machine; a manifest still declaring `limits.max_leaves` is refused.

**No default.** The limit is configuration, set by whoever deploys; a
number in the code would be right for one machine. Unset, there is no budget, and the worker says so
when it starts. Units are binary (`4G` is 4 GiB); a value that is not a size is refused by name.
Deriving the budget from the machine was rejected: the same comparison could then be declined on one
deployment of the "same" setting and not another. MAST's estimate is its table, and measures within
3% of peak memory on every ladder rung.

### 8.6 Each metric declares its correspondence

**Decision.** `metric.json` says what colours its view and links its two panels:
`"correspondence": "jaccard"`, the shared search (the default), or `"self"`, a pairing the metric's
own computation produces. A slice asks for `correspondence=shared` (the default) or
`correspondence=metric`, and the response names what it served (`comparison.correspondence`:
`"jaccard"` or the metric's name).

**Why.** A view shows two things: the metric's number, and a correspondence (per node a score for its
branch colour and a counterpart the jump follows). With the correspondence always Jaccard, the colours
could say "leaf-set overlap" while the header said "moved leaves", and the two could disagree. The
search is still not rewritten per metric; a metric whose own computation *is* a pairing may serve it.

**The contract.**

* `correspondence` is `jaccard` or `self`; anything else is refused by name, since a misspelt `self`
  read as the default would colour the trees by something the metric never said.
* `self` means two **reserved columns**, `similarity` (`float32`, semantics `ratio`) and
  `corresponds` (`uint32`, `index`), declared with exactly those types and meaning what the shared
  ones mean. A metric that does not declare `self` may not use those names.
* A value at **every** node, for its whole subtree, so a collapsed wedge is drawn from its own row.
* Stored in the metric's own directory as ordinary columns: written, versioned, projected and deleted
  with the metric. `project()` translates a `corresponds` column through the other tree's index, as
  for the shared one.
* `registry_pairs.correspondence_for` is the one place that decides what to serve.
  `order=difference` ranks by the correspondence served, cached per (pair, side, correspondence).
* A stored result that predates its metric declaring `self` is refused with **409
  `correspondence_not_computed`**, naming the `compute-pairs` command, never served from Jaccard.

### 8.7 One comparison is one metric

MAST and SPR are metrics in their own right, so a comparison is made by **one** metric and read only
as that metric declares:

* `/datasets` lists a pair once **per metric** (`PairSummary.metric`). The store and the row are
  unchanged: a pair computed with several metrics is one directory and one row, listed several
  times. `DELETE …?metric=` removes one metric's comparison; the last takes the trees with it.
* **Presentations** in the manifest are what may colour the trees, and the View menu offers exactly
  these plus Nothing:
  * `gradient`: the branches, by the metric's correspondence. It may name its legend ends
    (`"legend": ["low", "high"]`, written as text, never markup; otherwise "Identical / Diverged",
    which describe the shared correspondence) and `min_leaves`, the clade size below which its score
    says nothing: those branches are grey with a legend row "A leaf: nothing to measure", not strong
    blue, because agreement nothing measured must look absent. Divergence 2, SPR 2, triplet 3,
    MAST 1.
  * `categories`: each leaf by one or more disjoint `count` columns, 0 or 1 at a leaf;
    `categories[0]` names a leaf in none, `categories[i]` a leaf in `columns[i-1]`; a collapsed clade
    by how many of its leaves are in each, coloured by the last it holds any of. Colours are spread
    over the ramp.
  * none declared: one gradient from the correspondence, "Divergence" for the shared one.
* **`headline`** names the summary key the header shows, `of` what it is out of, and `to` when the
  number is a range.
* Slices are always asked under the comparison's metric with `correspondence=metric`.
  `correspondence=shared` remains the API default for clients that never ask.

**Evidence that this is adaptable.** `test_a_new_metric_brings_its_own_correspondence_with_no_server_code`
adds a plugin (a directory, a manifest, one function) and, through the real upload, worker and
routes, it is listed, computed, served with its own correspondence and ordered by its own similarity;
no server code knows its name. `metric.test.ts` gives `quillwort`, an invented metric, its declared
presentations and headline from the declaration alone. The web code names no metric.

### 8.8 Versions, and stale results

`version` is bumped whenever the meaning of a metric's numbers changes. A stored result from another
version is refused with **409 `metric_version_mismatch`** wherever a pair is opened (one handler for
`MetricVersionMismatch`, so no route lets it out as a 500), with a hint naming
`compute-pairs --only <pair>`.

### 8.9 A metric cites where its implementation comes from

Each manifest carries one `reference`, `{citation, doi}` or `{citation, url}` (`https://`, never
both), for **whose computation the user gets**. `/metrics` serves it with a resolved
`https://doi.org/…` link and the upload panel shows "Computed as in …". It is checked at load and
refused by name: a missing citation, a DOI that is not `10.xxxx/…`, or the old `references` list.
A test requires every shipped metric to name its implementation. The papers that *define* the
metrics are in *References and provenance*, not the manifests.

---

## 9. The metrics

Five ship: `rf`, `rf-treediff`, `triplet`, `mast` and `spr`.

### 9.1 `rf`: Robinson-Foulds, from the correspondence

**Decision.** The full symmetric difference of the two trees' non-trivial clusters,
`|C(T1) \ C(T2)| + |C(T2) \ C(T1)|`, singletons excluded, with a normalised value divided by the
largest RF possible for the two trees (0 identical, 1 nothing shared). Version 2.

**Why the full difference.** It is what DendroPy and ETE3 report (13,650 on the vibrio pair).
TreeDiff halves it (6,825), so `rf-treediff` differs by exactly a factor of two and says so.

**Derived, not recomputed.** A clade is exactly present iff its best Jaccard match is 1, since
Jaccard reaches 1 only at set equality, so `exact` is `similarity == 1.0` and RF needs no second
traversal. The shared count is computed **twice by different means** and the metric raises if they
disagree: the LCA test (a clade is present iff the smallest clade containing its taxa has as many
leaves) and Day's interval test (its taxa form a contiguous run of the other tree's leaf order that is
itself a clade). Left/right symmetry is asserted too.

**Why the cross-checks.** Three of the five RF implementations examined for this project returned
wrong answers on real input, all silently: TreeDiff's `rf_day` baseline returns 11,831 comparing a
tree with itself, a defect that grows with the tree; `phylodiff`'s RF is wrong; and TreeDiff's
weighted variants accumulate in `float32`, so on UPGMA branch lengths (totals in the millions) a
self-comparison returns −28.5 (built here with `double`).

### 9.2 `rf-treediff`: an independent implementation, as configuration

TreeDiff's `rf_postorder`, run as a `subprocess` metric. Different authors, algorithm and
representation from `rf`, and the same answer (halved), asserted on the paper's own example,
constructed pairs including caterpillars, the real pair, and self-comparison. `rf_postorder` rather
than `rf_nextsibling`, which recurses once per tree level. TreeDiff is pinned to commit `1fa132a` and
built by `native/build_treediff.sh`, which carries the five fixes it needs on current toolchains and
ends by reproducing the paper's documented example. It is GPL-3.0 and runs as a separate program,
never linked.

### 9.3 `triplet`: TreeDiff's distance, with its own correspondence

**The number** is TreeDiff's `trip_sht`, the count of leaf triples the two trees resolve differently.

**The colouring** is each clade's share of its own triples that both trees resolve alike: "Triplets
grouped alike". A triple is decided at exactly one node (the smallest clade holding all three), so
with `d(v)` the disagreeing triples decided at `v`, a clade's `D(A)`, the sum over its subtree, is the
triplet distance restricted to its leaves, and its score is `1 − D(A) / C(|A|, 3)`. At the root that
is one minus the normalised distance in the header, so the colours add up to the number. Unlike
Jaccard, a clade with exactly the same leaves in both trees can score low.

**Where the counts come from.** `trip_sht` already computes, at each node, the triples decided there
that both trees resolve alike, and only adds them up. `native/patch_trip_sht_nodes.py` patches it to
write them, one per node in pre-order, to a file (`trip_sht_nodes`); the printed distance is
untouched. A script, not a diff: the source has CRLF line endings, and each replacement is asserted to
apply exactly once, so an upstream change fails the build by name. The metric runs it both ways and
**refuses unless the per-node counts sum to the printed distance** in both directions. Node numbering
is our pre-order because this project writes the Newick. `trip_sht` assumes identical leaf sets and
aborts otherwise, so it only ever receives reconciled trees. Checked against brute force on 320
random pairs.

### 9.4 `mast`: moved leaves, computed here

**Decision.** The **maximum agreement subtree**: the largest set of leaves both trees arrange
identically. Every other shared leaf has *moved*. This project's own implementation, in C++ with a
Python reference (`native/src/mast.hpp`, `metrics/plugins/mast`), following Steel & Warnow (1993).

**Why it exists.** Every other metric answers *how different*; this one answers *which leaves*,
which is the list a biologist acts on. It is what the supervisor's R script computes with
`phangorn::mast`.

**Why not phangorn.** It keeps a vector of labels for every pair of nodes: 4.9 GB at 10,000 leaves,
and at the demo pair's 17,645 it crashed after 47 minutes. It is kept as the test oracle
(`tools/mast_phangorn.R`, with `mast(..., tree = FALSE, rooted = TRUE)`: the default `tree = TRUE`
returns a tree, and `setdiff` against it reports every leaf as moved).

**The algorithm.** For internal `u` (children `u1, u2`) and `v` (`v1, v2`):
`M[u,v] = max(M[u1,v1]+M[u2,v2], M[u1,v2]+M[u2,v1], M[u,v1], M[u,v2], M[u1,v], M[u2,v])`. A pair
involving a leaf needs no cell (a leaf agrees with a clade iff the clade contains it, an O(1)
interval test), so the table is internal × internal: `(n−1)²` cells of two bytes, four above 65,535
leaves. The kept set comes from one walk back taking the first term that reaches each cell's value,
so it is deterministic; where several agreement sets are equally large it may differ from
phangorn's, never in size. Polytomies are refused by name.

**Per node.** `moved` (how many of its leaves moved; a leaf 1 or 0), and its own correspondence:
a clade's `similarity` is the share of its leaves in the agreement subtree, its counterpart the LCA
in the other tree of its kept leaves (of all its leaves if none is kept); a leaf is linked to itself.
The LCA of a leaf set is the LCA of its first and last leaf in the other tree's order, so one fold up
the tree and one vectorised LCA query give every counterpart. Presentations: "Share of each subtree
kept" (branches) and "Kept or moved" (leaves). The header reads "Moved leaves 14,736 of 17,645".

**Evidence.** Sizes equal phangorn's on every ladder rung it finishes and on random pairs; native and
Python keep exactly the same leaves on 150 random pairs; removing one term of the recurrence fails
the tests. MAST is strict by design (16% of the demo pair is in the agreement subtree), and the
gradient remains the graded view. Memory is declared for the budget (§8.5).

### 9.5 `spr`: how many moves, and which leaves moved together

**Decision.** The rooted subtree-prune-and-regraft distance, with its agreement forest as its own
correspondence, computed by **rspr** (Whidden; v1.3.1, commit `4530e11`, pinned, built by
`native/build_rspr.sh`), run as a separate program and reported as a **range** unless the exact value
is small enough to search.

**Why beside MAST.** MAST says which leaves both trees arrange identically; SPR says how many moves
turn one tree into the other, and which leaves moved **together**. A clade of 100 leaves that moved
as one is 100 moved leaves to MAST and one move to SPR. For rooted trees **rSPR = MAF − 1** (Bordewich
& Semple 2005), checked here by breadth-first search over every SPR move on all 12,250 rooted pairs of
4–6 leaves. `phangorn::SPR.dist` unroots both trees and estimates, and fell below the exact unrooted
value on 570 of 2,000 pairs; it is not this metric's oracle.

**Why a range.** Exact rooted SPR is NP-hard, and rspr's exact search did not finish in 600 s at
1,000 leaves of the ladder. Its linear-time 3-approximation finds a forest of `a` blocks beyond the
root's with `d ≤ a ≤ 3d`, so the metric reports `spr_lower = ⌈a/3⌉` and `spr_upper`, the best forest
found (plain or `-cc`). The header shows "SPR distance 1,905 to 5,653" on the demo pair, and one number
when `exact`. The exact search is tried only when `spr_lower ≤ 100`, for at most 10 s.

**Reading rspr's output.** Leaves are sent as `L0..Ln`, so no label collides with Newick syntax or
with `p`, which is how rspr prints a root left in a block of its own. The root's block is the one
holding `p`, else the first printed (checked on 1,020 forests), and the metric's tests check every
block of every forest for agreement rather than trusting rspr.

**Per node.**

* `similarity`, how intact the clade is: `1 − (pieces − 1) / (leaves − 1)`, where `pieces` is how
  many blocks its leaves fall into. Blocks are vertex-disjoint, so `pieces` is the blocks rooted
  inside it plus one if any of its leaves belongs to a block rooted above: one prefix sum.
* `grouped` and `alone`: moved leaves in blocks of two or more (moved together, which MAST cannot
  say) or of one; they add up to `moved`.
* `moved`: leaves outside the forest's **largest** block, the backbone the view keeps. Not "outside
  the root's block": the approximation can leave the root in a block of its own, and then every
  leaf would read as moved.
* `corresponds`: the smallest clade of the other tree holding the clade's leaves.

Presentations: "How intact each subtree is" (branches) and "Largest block, moved together or moved
alone" (leaves: blue, teal, yellow, and red for a leaf in one tree only).

rspr is built without the Makefile's `-march=native`, which would tie the image to the build
machine's CPU. It is GPL-3.0, never linked or vendored; the Dockerfile ships only the binary, and
`deploy/README.md` says to offer its source with a distributed image.

---

## 10. Adding a metric

What a new metric takes, in one place.

1. **A directory** under `code/server/src/phylodelta/metrics/plugins/` holding `metric.json`.
2. **The manifest** (`MetricManifest.from_json`, `metrics/contract.py`):
   * required: `name`, `title`, `kind`. `python` needs `entrypoint`; `subprocess` needs `command`,
     `input`, `parse` (regexes for the scalars) and `timeout_s` (§8.2);
   * `version`, bumped whenever the numbers' meaning changes (§8.8);
   * `description`, `capabilities`, and `reference` (§8.9);
   * `limits.memory` for a metric whose memory grows faster than the trees (§8.5);
   * `outputs.summary` (labelled scalars) and `outputs.columns` (per node: `name`, `dtype`,
     `semantics`, `render`, `label`, `description`), from which a frontend can render a column it has
     never seen;
   * `correspondence`, `presentations` and `headline` (§8.6, §8.7);
   * `requires`: programs it runs, as paths or names on `PATH`. Where one is missing it is listed as
     not installed.
3. **What the code returns:** a `MetricResult` with the summary scalars and, per side, every
   declared column at every node, in **reconciled** indexing. The pipeline projects it onto the
   stored trees; the metric never does. A metric that cannot run raises `MetricFailed`.
4. **What it gets for free:** reconciliation and the leaf maps; the shared correspondence, and its
   view and ordering if it brings none; projection, storage, slicing, `order=difference`;
   `/api/metrics`, the upload form's choice, and the failure report.
5. **To make it live:** `phylodelta compute-pairs --metric <name>` on an existing store, or choose it
   when uploading. Each metric computed for a pair is listed as its own comparison.
6. **Its tests:** an oracle where one exists (phangorn for MAST, TreeDiff for RF), small trees whose
   answer is known by hand, and the shipped-manifest tests (`test_metric_manifest.py`), which every
   manifest must satisfy.

---

## 11. Slicing: what the client receives

### 11.1 The server summarises, so the client never receives what it would discard

**Decision.** `GET /api/v1/trees/{id}/slice?root=&budget=` returns a subtree already reduced to a
leaf budget. The client asks for what it can afford to draw and receives only that.

**Why.** The library already reduces a tree to a budget in the browser (`prepareTree`); applying the
same rule one step earlier means nodes the client would discard after downloading and parsing them
are never sent. Not "draw fewer nodes" but "never receive them". A slice's cost is the size of its
answer, because the interval encoding makes finding it free: at a 50-leaf viewport budget the
request takes ~1.6 ms and ~6 KiB from 1,000 leaves to 564,640.

### 11.2 Conservation: a slice defers detail, it never discards it

**Decision.** Every leaf of the requested subtree is either drawn or counted inside exactly one
wedge. A tip standing for an unexpanded clade is `truncated` and carries `true_leaf_count`, the
clade's size in the **full** tree.

**Why.** If a slice could drop clades silently, the user would not know something was there and
would have no id to ask for it with. Because it cannot, expanding a wedge is another slice rooted at
that wedge's id, and navigation needs no extra machinery. `displayed_leaves − wedges + hidden_leaves
== total_leaves` is asserted on every slice in the tests, at many budgets, on the real trees and on
deep caterpillars.

### 11.3 How the budget is spent

* **Largest subtree first**, the library's priority, so a tight budget spends its detail on the most
  prominent clades (`order=difference` changes this, §13).
* **An unexpanded clade is emitted as a wedge**, not descended into: across a wire there is no
  `origin` pointer back to the real subtree, so a tip that stands for 8,441 leaves has to say so.
  `true_leaf_count` is that pointer's wire encoding.
* **One unit is reserved per remaining sibling**, so no sibling vanishes. Taken literally, the
  library's apportionment lets the largest child consume everything: at a budget of 500 on vibrio it
  returns 500 leaves from one corner and loses the other 17,146.
* **Iterative.** The server summarises the real tree, 604 levels deep, so the summariser is a stack
  machine, tested on a 5,000-level caterpillar.
* **`budget` is capped** at 50,000 tips and refused below 1 (422): a guard against one request
  materialising a 500k-leaf tree, not a recommendation.

### 11.4 Slices carry stored ids; parents are local

`nodes.id` is the pre-order index in the **stored** tree: the join key for comparison values,
isolate compositions and the next slice request. `nodes.parent` is an index into the returned arrays
(−1 at the slice root), because it exists only to rebuild the nesting, and `parent[k] < k` holds by
construction, so a client builds the tree in one forward pass.

### 11.5 `keep`: one node that must be drawn as itself

`slice?keep=<node>` sorts the child holding that node ahead of its siblings at every level, so the
path down is expanded before the budget is spent elsewhere. Nothing is added to its allotment: going
first is when `remaining − siblings_left` is largest, and a top-up would come out of the units held
back for siblings and drop them. Conservation holds either way.

`keep` is best-effort: a clade needs an allotment of 2 to be expanded, and down a deep path from a
distant root it may not get one. So the slice says where the node went: `kept: {node, exact,
label}`, the node itself where it was drawn (`exact: true`) or the wedge containing it. Only the
server can answer this, because a wedge's subtree is not in the slice. A `keep` outside the
requested root (a client racing a navigation) answers `kept: null`; an id the tree does not have is
refused.

### 11.6 A jump is one request

`slice?around=<node>&min_leaves=` climbs from the node to the first ancestor holding at least
`min_leaves` leaves (the same `climb` as `/ancestor`, §14.1), and returns that slice with the node
kept and the chosen root in `root`. A test asserts it equals the two-request answer exactly. `around`
with `root` or `keep` is refused by name. It halves the round trips of the commonest navigation: at
300 ms per round trip a jump waits a median 351 ms instead of 672 ms.

---

## 12. Serving comparison values

### 12.1 Values are gathered, never recomputed

Comparison values are stored by stored pre-order position (§7.5), the same index a slice reports in
`nodes.id`. Serving them for a slice is a gather at those positions: no search, no join, no
per-request state.

### 12.2 One round trip by default, two when they help

`GET /trees/{id}/slice?compare={pair}&metric=` returns topology and values together, built from the
very `id` array the response carries, so they are aligned **by construction**.
`GET /comparisons/{pair}/slice?tree=` returns values alone, for a client that already holds the
topology and only wants to switch metric. It re-runs summarisation, which is deterministic and tested
to be so, and returns `nodes.id` as well, so a client can check the alignment rather than assume it.

A pair is addressed by **tree id** (`?tree=vibrio-nj`), never "left"/"right", which a client would
have to track and could silently get wrong. A tree outside the pair is a 400 naming both members.

### 12.3 Absent values are `null`

A node with no counterpart is served with `similarity: null` and `corresponds: null`. JSON has no
NaN (a document carrying one is rejected by strict parsers and by `JSON.parse`), and the in-store
`0xFFFFFFFF` would arrive as a plausible node id. A test asserts the response bytes contain no `NaN`.
A leaf with `corresponds: null` exists in only one tree, and the view draws it as such.

### 12.4 The API carries measurements, never presentation

`similarity` is a measurement, `corresponds` a node id, `exact` a verdict, `true_leaf_count` and
`truncated` facts about the slice. The API contains no colour, scale, size or style. What the backend
owns is *which data exists*; what it looks like is the frontend's.

---

## 13. Navigation order

**Decision.** `?order=size|difference` on both slice endpoints. `size` expands the largest clades
first (the overview); `difference` descends towards the worst disagreement beneath each branch.

**Why on the server.** The backend decides which nodes exist in a response, because reduction
precedes transmission (§11.1). Ordering is the same decision: a client cannot reorder by values it
has not been sent. This is the one place where presentation policy meets the backend.

**The measure: `max(1 − similarity)` over the subtree**, the worst disagreement anywhere beneath a
node, by the correspondence being served (§8.6). Scored by how many of the 50 most-diverged
substantial clades a slice contains, it finds 7× what `size` finds at a budget of 100. The sum
re-derives subtree size (rank correlation 0.57 with size) and the mean averages one badly diverged
clade away inside a large, well-matched one; at a budget of 100 the mean found none.

**Ordering changes where detail goes, and nothing else.** The budget is still spent in leaves, every
child still receives at least a wedge, conservation is asserted under both orderings, and both slice
endpoints are tested to agree node for node under `difference`. The priority is cached per
(pair, side, correspondence).

---

## 14. Finding a node: ancestor and search

### 14.1 `GET /trees/{id}/ancestor`: widening a jump

A leaf's cross-tree match is exact (leaves correspond by label), so it is itself a leaf, and a panel
rooted at a leaf shows one dot and no context. The receiving panel cannot widen it: it holds only the
slice it asked for, and the arriving node is by construction outside it. So the server climbs the
`parent` column to the first ancestor holding at least `min_leaves` leaves and returns it, with
`climbed` and `reached_root` so a caller is told when the climb ran out of tree.

There is **no ceiling** on the climb. On the ladder-shaped clades UPGMA produces, a tip's ancestors
step 1 → 2 → 3,311 leaves, so a cap set to the viewport stops at two dots and a line, which says the
leaf exists and nothing about where it sits. Keeping the target drawn in a large ancestor is `keep`'s
job (§11.5), and it works at any size. The cost is a handful of integers off memory-mapped columns.

### 14.2 `GET /trees/{id}/search?q=&limit=`: finding a name

A name behind a wedge is not in the client's slice, and sending every label so the client could
search would be the whole-tree download this project argues against. The server searches one tree and
returns stored node ids, which the existing jump already takes.

* **Every node with a real label**, not only leaves: goeBURST and uploads can name internal nodes.
  `""` and `_` are not names and never match.
* **Exact, then "starts with"**, prefix matches shortest first and then alphabetically, which puts
  numeric sequence types in numeric order without parsing them. "Contains" is not offered: for
  numbers it is mostly noise (`1203` inside `11203`).
* **Case-insensitive**, for uploaded trees with names.
* **No match is a 200 with `total: 0`**, since "not in this tree" is the useful answer for a
  comparison. An empty query is refused by name (`empty_query`).
* **The index** is two sorted Python lists (keys and node ids), built on a tree's first search and
  held for the life of the process like the readers beside it: ~2 µs for an exact lookup, 45.8 MB
  and 0.7 s to build at 500,000 nodes. A numpy string array was rejected because its fixed width is
  the longest label.

### 14.3 The navigation sweep

`tools/validate_navigation.py` drives the real route functions over a whole pair: it expands every
wedge from the root until the tree is exhausted, checking that each slice is rooted where asked, its
arrays agree in length, every node lies inside the requested interval, leaves conserve, and the union
over the walk is **exactly** the tree's leaf set. Then it jumps from **every leaf in both directions**
and checks the counterpart's label, that the widened root is a true ancestor, that it holds at least
`min_leaves` unless the climb reached the root, and that the slice there draws the target as itself.
Unmatched leaves must equal reconciliation's dropped count. It takes a metric name to jump by that
metric's correspondence.

---

## 15. Isolate data

### 15.1 Served filtered, per visible leaf

Metadata, not topology, is the largest input: the vibrio TSV is 8.4 MB against 1.3 MB for both
vibrio trees. It is ingested into a dictionary-encoded column store (6× smaller) and served per
request for the leaves on screen: ~25 KB for a 500-tip slice, 344× less than the file.

### 15.2 Rows, not per-key counts

Isolates are stored as rows of dictionary-encoded columns, so the row stays intact. Marginal counts
cannot answer an AND query: knowing that 254 isolates are Bangladeshi and 30 human-source says
nothing about how many are both, and "Bangladesh or India **and** human source" is exactly what a
filter UI asks.

### 15.3 Sorted by the key column, indexed by range

Rows are sorted by the key column, so one leaf's isolates are a contiguous run (the same move as the
interval encoding) and a slice's worth is a handful of range reads. Keys are **strings**: the exports
carry `NaN`, `-2` and `-14` where no sequence type was assigned, and matching against leaf labels is
then exact by construction.

### 15.4 Facets are chosen by rule

A column becomes a queryable facet unless it is an identifier by name, has fewer than 2 or more than
5,000 distinct values, or is the key column. Rules rather than a list, so a different export works.
Survivors are reported with their cardinality, and `segmentable` marks those under 200 values:
wide-but-useful columns (`Source Details`, 1,264 values) are kept and flagged, since they cannot
colour a chart but can filter one.

### 15.5 "No data", "filtered out" and "counted" are three states

Every requested leaf is answered with `total` (isolates passing the filter) and `available` (before
filtering). 3.9% of vibrio leaves and 10.9% of clostridium's have no rows at all, and without both
numbers "this clade has no data" and "your filter excluded everything" look identical. Blank cells
are a value: a segment with `value: null`. A filter value that matches nothing is a 422, not an empty
result, so a typo cannot read as a finding.

### 15.6 The uploaded table names its key column; TSV or CSV

**Decision.** An upload says which column holds the tree's leaf labels (`left_isolates_key` /
`right_isolates_key`); the web app offers one dropdown filled from the header (the columns both
headers share, when there are two tables), pre-selecting `ST` and otherwise requiring a choice. A tab
in the first line means TSV, otherwise CSV, with quotes, `""` escapes and a BOM handled. The key is
recorded in the store's meta (`key_column`; a store without one is read as `ST`) and is not a facet.
An API client that sends no key gets `ST`.

**Why.** A fixed `ST` refused every table whose leaves are named by isolate, strain or sample id.
The choice is required when there is no `ST`, because taking the first column would join on a guess.

* **Checked at upload.** Empty or duplicated column names, an unclosed quote, and a key the header
  lacks are refused at once, by name, with the columns the header has. The same rules run in the
  server (`isolates/table.py`) and the browser (`web/src/upload/tableHeader.ts`), so a header the
  browser accepts is accepted at upload.
* **The header is read in the app, not the library.** The library never sees a table; the join is
  the server's. A table parser in the library would be the first step towards joining in the
  browser, which is the model this project argues against.
* **Exact matching after trimming.** Near misses are reported, not joined on a guess.

### 15.7 What did not match is reported

The join report, per side in `/status` (`isolates.{left,right}`): rows, rows whose key names no leaf
(with up to ten examples), rows with a blank key, leaves with no rows. Stored as JSON on the
comparison row, because it exists only in the worker, minutes after the request.

**A table that names no leaf does not fail the comparison.** It is almost certainly the wrong column
(vibrio's table keyed by `Country` matches none of 17,645 leaves). The trees and their correspondence
are good, so the comparison completes, that table is not stored, and the reason, with examples of
the column's values and of the leaves, is in `/status` and shown above the trees.

### 15.8 One table for both trees is said, not inferred

The upload sends `isolates_shared` when one table covers both trees; the worker joins it to each tree
and stores it per tree (each join has its own unmatched rows; the copy is removed with the
comparison). `left_isolates` alone, without the flag, is the left tree's only. Looking up typing data
by declared species applies only to catalogue trees.

### 15.9 Isolate stores are keyed by dataset

An uploaded table belongs to one uploaded tree, and two users may both upload salmonella, so stores
are keyed by the dataset id, which is unique and owned. The `{species}` path parameter is an isolate
set id; for catalogue data it happens to be a species, since sequence-type numbering restarts per
species and the two demo tables share no namespace.

---

## 16. Errors and the API contract

### 16.1 One error shape, with a code to branch on

Every non-2xx response carries `detail` (a sentence for a human), `code` (a stable identifier) and
optionally `hint` (the request or command that answers it). Validation failures use the same shape
plus an `errors` array naming each field, with the location prefix (`query.`) stripped. A client
branches on `code`, so `detail` can be reworded; and one shape means one error contract, not the
application's and the framework's.

### 16.2 The OpenAPI document states the conventions

`/docs` is the contract handed to an integrator, so it states what the endpoint list cannot show:
pre-order node identity, positional payloads, slice conservation, and the versioning policy (§2.5).
The error model is declared on every route.

### 16.3 The README is executed

`test_readme_walkthrough.py` extracts every `localhost:8000` URL from the server README and replays it,
reading the method from the `curl` line. The README is the deliverable handed to an integrator, and
restating its URLs in a test would drift just as the README would.

### 16.4 A committed fixture, so the suite runs anywhere

`tests/fixtures/datasets/` is a 6 KB synthetic dataset, and `test_pipeline_end_to_end.py` runs the
offline stages and the API against it. It reproduces the shapes that break things rather than being
merely small: a unary root, mismatched leaf sets, sequence types with no isolates and isolates in no
tree, blank cells, a goeBURST file the catalogue must skip, and a constant column facet selection must
drop. Tests needing the real datasets skip without them.

---

## 17. Ownership and the database

### 17.1 Everything is owned

Users upload trees and their typing data; each user's datasets are their own, and results persist.
So the store holds data that exists nowhere else, and identity, ownership, job state and deletion
are relational and concurrently written.

### 17.2 SQLAlchemy, SQLite by default, PostgreSQL by URL

The database holds ownership and job state; the bulk stays in flat files (§2.3). SQLite by default,
PostgreSQL through `PHYLODELTA_DATABASE_URL`, and the same code runs on both. SQLite is in the
standard library and SQLAlchemy a pure wheel, so the backend still runs from `uv sync` and a
directory, with no service to install.

It deliberately does not hold:

* **a users table.** `owner_id` is an opaque string from the identity layer (§20);
* **tree metadata.** Leaf counts, depth, species and method stay in each store's `meta.json`, which
  is authoritative and self-describing. Two sources of truth for one fact drift.

**Engines are cached by URL**, and `using_store()` scopes the offline commands, so a store and its
ownership rows always land together. A cache keyed by nothing is a cache keyed by the first caller:
asserted by `test_pointing_at_another_store_yields_another_database`.

**Schema changes are additive.** `create_schema` adds missing tables and missing **columns**, taking
existing rows' value from the model's default. A renamed, retyped or dropped column is refused
loudly, because guessing means silent data loss; that refusal is the point to adopt Alembic.

### 17.3 Owner is a column, never a path

`store_path` never contains the owner id, and a test asserts it. Sharing between users is then a
new table, not a data migration.

### 17.4 Every data endpoint is owner-scoped

* **Only `/health`, the documentation and the OpenAPI document are public** (`PUBLIC_PATHS`);
  `test_no_route_can_be_reached_without_a_principal` calls every declared route without credentials
  and requires a refusal, so a new endpoint is covered the moment it exists.
* **"Not yours" and "does not exist" return the same 404 with the same code**, so ids cannot be
  discovered by probing. Errors never enumerate what exists; they point at `/datasets`, which answers
  for the caller.
* **Ownership is checked before the store is opened**: opening one builds memory maps and decodes
  labels, which would be wasted, and would tell the two 404s apart by timing.
* **A comparison is reachable by owning both its trees** (`pair_or_404`), so it cannot outlive
  access to the trees it was computed from.
* **`/datasets` reads the database**, an owner's datasets and the comparisons that exist, with their
  evidence read back from what the computation recorded. A recorded dataset whose store is missing is
  skipped, not fatal. A pair is listed because a row says it exists, never because two owned trees
  could be paired.

---

## 18. Uploads

### 18.1 The unit is a comparison

```
POST /api/v1/comparisons            (multipart)
  left_tree, right_tree             required   Newick
  left_isolates, right_isolates     optional   TSV or CSV
  isolates_shared                   optional   one table for both trees
  left_isolates_key, right_isolates_key        the key column (default ST)
  left_species, right_species       optional
  metrics                           optional   comma-separated, default rf
  name                              optional   display label
-> 202 Accepted   {"id": ..., "status": "pending"}
```

The user's session is "here are my two trees", so one request carries both and their typing data.
Trees stay individually addressable (`/trees/{id}/slice`); the bundle is how they arrive. Comparing a
new tree with one already uploaded means uploading it again: duplicate storage, accepted for a
simpler model.

### 18.2 The request receives; it does not compute

The endpoint takes the bytes, checks they are plausible, writes a `pending` row and returns **202**.
Ingesting and comparing large trees takes seconds to minutes, which is not work to do while a proxy's
read timeout runs down; parsing synchronously would make the request's duration depend on its input.
What makes 202 safe: **`dataset_for` serves only `ready` rows**, so nothing half-built can be read
(`test_an_uploaded_tree_is_not_servable_until_a_job_has_run`).

### 18.3 Streamed, and bounded while streaming

Files are copied to disk in 1 MB chunks and the size limit (`PHYLODELTA_MAX_UPLOAD_BYTES`, 128 MiB
per file by default) is enforced **during** the copy. The endpoint is a plain `def`, so FastAPI runs
its blocking reads on a threadpool rather than stalling the event loop. Measured: six concurrent
44 MB uploads left the API at its 27 MB baseline RSS.

### 18.4 Cheap checks at the door, thorough ones in the job

The request checks that a tree is non-empty, starts `(` and ends `;` (4 KB from each end), that a
table's header is well formed and names the key column, and that every requested metric exists. It
does not parse: a 25 MB parse in a request would buy a better error at the cost of §18.2, and the job
must handle failure anyway.

**An unknown metric is a 422 naming what the server has**, checked before a byte of the bundle is
read; a silent fallback to the default would produce a comparison the user did not ask for.
Duplicates are dropped.

### 18.5 A bundle is whole or absent

* **On disk:** any refusal removes the whole bundle directory.
* **In the database:** the two datasets and the comparison are written in one transaction.
* **Between the two:** if the database write fails after the bytes landed, the bytes are removed.
* **A `bundle.json` manifest is written last and atomically**, so a directory without one is debris
  from an interrupted upload, recognisable without the database.

### 18.6 Identifiers

The comparison id is the pair id, `{left_id}__{right_id}`: one identifier everywhere, not an upload
id to translate. Dataset ids are generated, never derived from filenames, so two users uploading
`tree.nwk` do not collide. `display_name` is on the comparison row: the user names the comparison.

### 18.7 The metrics live on the row

`Comparison.metrics` holds what was asked for, and the worker computes that. A worker flag would
apply to whatever job the worker happens to claim, so the result would depend on which process
picked it up. An explicit argument still wins, which is how a rebuild asks for something specific.

### 18.8 Status answers for every state

`GET /comparisons/{id}/status` answers pending, running, ready and failed, with a `ready` boolean so a
client polls a boolean rather than matching strings, the failure's reason, the metric report (§8.4)
and the isolate join report (§15.7). One endpoint for the bundle: a comparison is what was asked for.

---

## 19. The job queue

### 19.1 The database is the queue

No Redis, Celery or RQ: a broker is a second service to run, for a workload of a few jobs a minute.
The comparison row **is** the job (one job per comparison, with the same lifetime; a `jobs` table
would add a join and a second status). Workers poll; `LISTEN/NOTIFY` would only work on PostgreSQL.

### 19.2 Claiming is a conditional UPDATE

```
UPDATE comparisons SET status='running', ... WHERE id=? AND status='pending'
```

Exactly one worker sees `rowcount == 1`. No `SELECT FOR UPDATE`, which SQLite lacks, so one
implementation is correct on both engines. `test_every_job_goes_to_exactly_one_worker`: eight worker
processes racing for 200 jobs, zero duplicates.

### 19.3 A lease, because workers die

A running job refreshes `heartbeat_at` every 30 s **from a background thread** (the work is one long
call with the GIL released, and a heartbeat between steps would expire inside the longest one), and
any worker returns a job whose heartbeat is older than the 300 s lease. The margin is wide because
the costs are not symmetric: waiting is a delay, stealing is duplicated work against the same
directory. `heartbeat` is scoped to the holder. **Retries are bounded** at 3: a comparison that
reliably kills its worker fails with that stated rather than cycling forever.

### 19.4 The worker runs the CLI's pipeline

`ingest_tree_file`, `ingest_tree_arrays` and `compute_pair` are the functions the offline commands
use. An uploaded tree and a catalogue tree are the same kind of thing and are canonicalised, stored
and compared identically; a second path would be the same code with its own bugs. One deliberate
divergence: no shared label raises `NotComparable`, which fails an uploaded job with the reason where
the catalogue sweep skips the pair.

Anything raised becomes `failed` with the reason on the row; a worker that dies instead is handled by
the lease.

---

## 20. Authentication

### 20.1 One interceptor, before routing

**Decision.** Identity is resolved by middleware before a route is resolved. A route handler asks
for `owner: str = Depends(current_owner)` and gets an opaque id; `current_owner` only reads what the
middleware resolved. Making an endpoint public means naming it in `PUBLIC_PATHS`, a visible list.

**Alternative.** A dependency on each route, which is a check someone must remember to add: an
endpoint added without it is open, and nothing shows the absence. Middleware inverts the default, and
the test calls every route without credentials (§17.4).

### 20.2 Three interceptors, one seam

An interceptor answers one question, *who is this request for?*, and returns a `Principal`. Nothing
downstream can tell which one ran.

| `PHYLODELTA_AUTH` | interceptor |
|---|---|
| unset, `none` or `mock` | a fixed user (`local`, or `PHYLODELTA_MOCK_OWNER`); nothing verified, for the demo |
| `header` | the owner from a trusted header: not authentication, but some properties (a dataset invisible to a non-owner) need two identities to show |
| `jwt` | a signed bearer token, RS256 against a provider's JWKS or HS256 against a shared secret |

**Integrating with PHYLOViZ is writing a fourth and selecting it**, with no route, service or model
change: `test_swapping_the_interceptor_changes_nothing_downstream`. PhyloDelta keeps no accounts and
no passwords; identity is a platform concern, and duplicating it per module would duplicate a security
surface.

### 20.3 The mock is loud

An unrecognised `PHYLODELTA_AUTH` is a start-up failure, never a fallback to the mock. The service
logs a warning at start naming the user every request becomes, and the principal carries `mock: true`,
surfaced at `GET /api/v1/me`, so a client can say "demo mode" rather than present a hardcoded user as
signed in. The mock's subject is the owner the offline pipeline writes, so the demo catalogue is
readable in the demo.

### 20.4 What the JWT interceptor refuses

Each is tested, because a check that passes everything looks identical to one that works:

* **algorithms are pinned by configuration, never read from the token** (algorithm confusion: an
  RS256 public key used as an HS256 secret; `alg: none`);
* **the issuer is configured, never discovered**: keys come only from the configured JWKS URL, or a
  token could nominate who vouches for it;
* **`aud` is required**, or any token the same provider issued to another service would pass;
* **`exp`, `iss` and `sub` are required**, with 30 s of leeway;
* **refusals do not say which check failed**;
* **a HMAC secret shorter than 32 bytes is refused at start** (RFC 7518 §3.2), as is an empty
  algorithm list; configuration is validated when the process starts, so an incomplete setup never
  serves traffic. An empty `PHYLODELTA_JWT_ALGORITHMS` reads as unset (`RS256`), because compose
  passes an unset placeholder as `""`.

### 20.5 Owner ids are namespaced by issuer

`owner_id` is `{issuer}:{subject}`, since two providers can both mint `sub: "12345"`; without an
issuer configured it is the subject alone.

### 20.6 Fail closed; CORS is not the protection

An interceptor that raises unexpectedly produces a 503, not a request. `/health` is public so an
orchestrator can check liveness; it reports the service, the store and the queue depth, nothing
owned. `/metrics`, the metric catalogue, needs a principal.

CORS origins are configurable and default to `*`, with `allow_credentials` false. Credentials are
bearer tokens, which a browser never attaches by itself, so a hostile page can reach the API but has
nothing to send; the token is what protects the data. Cookie auth would bring CSRF with it.

### 20.7 What this is not

A resource server, not an OAuth provider: it validates tokens and runs no login flow, which belongs to
the frontend or PHYLOViZ. Scopes are parsed and carried but no route consults them: authorisation is
ownership, checked in the database. There is no user table and no revocation; short token lifetimes
are the provider's setting.

---

## 21. Retention and deletion

### 21.1 A successful job discards the raw upload

The store regenerates Newick from its columns (`newick_writer.to_newick`), so the original files buy
byte-exact provenance and not the ability to recompute, and they are 69% of a stored comparison. A
**failed** job keeps its bundle, because there the file is the evidence of what went wrong.

### 21.2 No expiry clock, no quota

A comparison lives until somebody deletes it. On a single research VM, unbounded growth is a disk that
needs attention, which is visible and recoverable; a timer is a result vanishing under the work about
to cite it. So `DELETE /api/v1/comparisons/{id}` is the only way data leaves, and it removes the
derived stores, not only the rows.

### 21.3 Deletion is owner-scoped and ordered

* the same 404 for "not yours" as for "no such id" (§17.4);
* **the comparison row first** (the dataset rows carry foreign keys to it), then the datasets nothing
  else refers to, then the files. A crash between steps leaves files without rows, which is inert;
  the other order would leave rows pointing at nothing;
* **a tree another comparison still uses is kept**, by a real reference check;
* `?metric=` removes one metric's comparison and keeps the pair's others (§8.7).

### 21.4 Delete wins over a running job

The worker re-checks the row after computing and before recording success; if it has gone, it
discards what it built. Refusing the delete would strand a user behind their own long job, and
finishing into a deleted row would leave orphaned stores.

---

## 22. Re-rooting

### 22.1 A re-root is a new comparison

**Decision.** `POST /api/v1/comparisons/{id}/reroot` with `side`, `node` and `replace` builds a
**new** comparison, as an upload does.

**Why.** Every metric here is rooted: RF counts clades, and triplet, MAST and SPR all read the root.
A re-rooted tree is a different tree to every one of them, and its correspondence and metrics are
functions of the rooted clades, so there is no cheaper update to make.

### 22.2 The request checks; the worker re-roots

The request checks the owner, the comparison's state, the side, and the node against the stored
`parent` column (`check_reroot`, three reads), then **hard-links both stored trees** into a bundle
(`uploads.accept(linked=…)`), queued with the original's metrics, and answers 202. The worker
re-roots one tree and stores both through `ingest_tree_arrays` (the canonical checks of an upload,
without a parse), then runs the same `compute_pair`. Nothing size-dependent happens in the request,
and the hard links keep the snapshot even if the original is deleted before the job runs.

### 22.3 The algorithm

`reroot(arrays, node)` puts the new root at the **midpoint** of the branch above the node, reverses
every parent pointer on the path to the old root (each reversed node taking the length of the edge
that led down to it), and removes the old root, now unary, by unary suppression, which adds its two
edges. NaN ("no length given") stays NaN. Every leaf-to-leaf path length is unchanged. Iterative and
linear in the nodes, tested so.

**Refused by name:** the root (no branch above it); a child of the root (the same rooted topology,
so every metric would answer as before); an id outside the tree. These answer at once, and the menu
disables the same items with the same reasons. A result deeper than the 16-bit depth column (§4.4) is
known only from the whole tree, so it fails the new comparison in the worker; the original is
untouched.

Only "Re-root here", on a node the user chooses. Rooting one tree as the other is rooted is not
offered.

### 22.4 New ids

A re-root renumbers almost every pre-order id, and ids are what everything holds: a reader and label
index per tree id in every server process, the browser's slice cache, every URL. Rebuilding under the
old ids would attach the old tree's values to the new tree's clades wherever it had been read. So the
new comparison has new dataset and comparison ids, opens at its root, and the cache starts clean.

### 22.5 Typing data is copied by label

The raw tables were discarded at build (§21.1), and they need not be re-joined: an isolate store is
keyed by leaf label, never by node id, and a re-root changes no label. The job copies each side's
isolate store and join report to the new dataset id. A copy, never a shared directory, so deleting
either comparison cannot take the other's data.

### 22.6 The original

* **Kept by default**, and marked `superseded_by` once the new comparison is ready; the list and the
  original's view say so, and the new one's header offers "Back to the previous rooting".
* **With `replace`** (confirmed in the dialog), the original is deleted, by the ordinary deletion,
  once the new one is ready, and a record (old id, new id, owner, date) makes **its owner's** old
  links answer 410 `comparison_rerooted` with where it went; everyone else gets the 404 of an id that
  never existed. The record is written only for a deletion the re-root made. Deleting the new
  comparison removes it; replacing that one in turn repoints it.
* **A failed re-root is only a failed new comparison**: nothing about the original changes until the
  new one is ready.
* **The header shows the number before and after**: the original's summary per metric is kept on the
  new comparison's row.

The library's `rerootTree` and `TreeViewer.reroot` re-root a tree the browser holds. The comparison
view holds slices, so it does not use them; they remain for consumers that hold whole trees.

---

## 23. The demo catalogue

### 23.1 The demo is named species, built offline

`datasets/gen_trees` is the demo's source. `phylodelta build-all` ingests the trees, computes the
pairs and ingests the isolate tables, as the owner the mock interceptor uses; `--if-empty` makes the
container's start-up seed a fresh volume and do nothing on a populated one. It is also how the tests
build a real store and how every measurement was produced.

The demo species are named: `PHYLODELTA_DEMO_SPECIES`, default `vibrio,clostridium`. A tree of
another species in the folder is left out of the build and of the comparison sweep, and named, so a
generated tree dropped there is never paired with the demo trees across species.

**The demo comparisons are one per metric**: vibrio NJ against vibrio UPGMA, the same isolates by two
methods, by RF, MAST, SPR and triplet. A metric whose program is not built is skipped, by name.

### 23.2 Rebuilding a deployed store

* `compute-pairs` sweeps **only the catalogue's trees**, never uploads; `--only <pair>` may name any
  pair, which is how a stale one is rebuilt.
* `record_computed_pair` keeps an existing row's owner: a rebuild must not move an upload out of its
  uploader's list.
* A stale metric result answers 409 with the command that rebuilds it (§8.8); `build-all --if-empty`
  does nothing on a populated volume.

The demo comparisons are ordinary comparisons, deletable like any other: a marker for "seeded" would
reintroduce two kinds of comparison. Restoring them is `phylodelta build-all --if-empty`.

---

## 24. The library

### 24.1 The boundary

`phylo-tree-viewer` is a standalone npm package and is **backend-agnostic**: nothing under its `src/`
imports anything outside it, and the dependency arrow points one way, app → library.

* **Data in, never fetch.** Trees, isolate counts and colours arrive through options and setters; the
  library never makes a request. The web app fetches from the API and hands it data.
* **Composable operators.** Each interaction is an operator in its own file, talking to the viewer
  only through its public surface: events, the node- and edge-reducer pipelines, the collapse hook and
  the right-reserve hook. Any subset attaches to any viewer, which is what made the comparison view
  possible without a comparison mode inside the viewer.
* **Structure-preserving transforms.** Sibling ordering and reflection change the drawing, never the
  topology, links or branch lengths.

### 24.2 What belongs in the library rather than the app

Statements about *how a comparison is presented* live in the library, because it draws it:

* **`trueLeafCount`**: a server-summarised clade has no children to count, so the consumer supplies
  the real size and wedges are drawn to it;
* **an incoming `collapsed` flag** is honoured, so a server that already decided which clades are
  wedges can say so;
* **the comparison report** (`export/comparison_report.ts`): the panels, gradient, wedges and bars
  are drawn here, and a report assembled elsewhere would describe a picture it cannot see. The app
  keeps only the shape of this backend's JSON.

### 24.3 Export: one layout, three files

`renderReport` produces HTML; the PNG and PDF are **rasterised from that same HTML** through an SVG
`foreignObject`, as `snapshot.ts` does for the panel overlays, so the three cannot drift apart. The
report's CSS is scoped to `.report` (a `foreignObject`'s root is a `div`, not `body`), and `measure`
awaits `img.decode()` so figures are measured at their real height. The PDF is written by hand, a page
per slice each carrying a JPEG, because a PDF embeds JPEG verbatim (`DCTDecode`).

### 24.4 The client cache

The library's `CacheManager` is a two-tier LRU (warm and rendered queues, an eviction callback).
The web app holds every slice it has received in one:

* **keyed by the request**: tree (percent-encoded, since a tree id is user-supplied and a collision
  would serve the wrong tree), root, budget, comparison, metric, correspondence, order and `keep`.
  Not by options that change only the drawing (clade labels, wedge size, tree order), which would
  discard a good response every time one was toggled;
* **bounded at 2 MiB**, a constant, because the claim is that the frontend's memory does not grow
  with the tree. Entries are charged by an estimate of every array the slice carries, never a
  constant, since slices differ by an order of magnitude. A slice larger than the whole budget is not
  cached (`RangeError`) but is still shown;
* **the rendered tier is the slice each panel draws**, at most two entries protected from eviction,
  released when a panel unmounts; eviction stays O(1);
* **reload discards that tree's entries** (`CacheManager.keys()`), since a rebuilt store keeps its id;
* `registerPending` is not used: `useSide` deduplicates with an `AbortController` and a sequence
  number, and sharing one promise between panels would let either panel's abort reject the other's
  request.

The cache is the `phylo-tree-viewer/performance` entry point, so importing it does not import Sigma
and its WebGL context.

### 24.5 Packaging

The library builds to `dist/` (ESM and `.d.ts`). Each `exports` entry lists `source` (the TypeScript)
first, then `types` and `import` (the build). The web app enables `source` in its Vite, Vitest and
TypeScript configs (`customConditions`), so the workspace needs no build in its development loop,
while an app outside the repository gets `dist/`. Pointing the workspace at `dist/` (a build before
every test) and rewriting `package.json` at pack time (a published manifest nobody reviewed) were
rejected.

`npm run check:package` packs the library as `npm publish` would, unpacks it into an empty app, and
checks the tarball holds the build, types, README and LICENSE and no source or tests; typechecks an
app against it with `skipLibCheck: false`; bundles it with Vite under default conditions; and imports
`/performance` in Node. Known limit: under `moduleResolution: "nodenext"` the declarations'
extensionless imports resolve to `any`; bundler resolution (Vite, webpack, Next) is unaffected.

---

## 25. The frontend: structure

`code/web` is React 19 + Vite. It owns navigation, menus and the upload form; the library owns
rendering.

### 25.1 One `createComparison`, then `setTree`

The two panels are built once and navigation replaces their contents: rebuilding two Sigma renderers
per expansion is expensive and loses the camera. Providers are read through refs, since the library
keeps the functions it was given at construction.

### 25.2 The budget is a property of the viewport

How many leaves to ask for comes from the panel's measured height at ~14 px a leaf, quantised to 25
so a layout settling from 600 px to 577 px does not cost a request. It is **zero** before
measurement, so a panel makes one request, not two. Asking for more than the panel can draw would
fuse the terminals into a solid bar: the request succeeds and the picture is worse.

### 25.3 The URL names what is on screen

The comparison (`m=` its metric), both navigation paths, and every view option are in the hash, so a
refresh or a shared link shows the same figure. Only non-defaults are written, so older links still
open as meant. `replaceState`, so Back is not "undo one expand".

### 25.4 Values are carried on the node

`similarity` travels on the drawn node rather than being looked up by id: a stored id is a pre-order
index *within one tree*, and the two trees' ranges overlap. Divergence is `1 − similarity`. Identity
in the view travels in `metadata.storedId`, never in a label.

### 25.5 Menus answer, they do not grey out

A context-menu item is **omitted** where it could never apply, and **shown with a reason** where it
applies but cannot run. "Find this leaf in the other tree" stays clickable for a leaf with no
counterpart and reports *not in the other tree*: that is the answer to the question, not a reason it
cannot be asked. A clade is refused, because a clade corresponds by best overlap and offering to jump
would present a guess as a location.

### 25.6 The metric chooser reads the server

The upload form offers the available metrics from `GET /api/v1/metrics` rather than a list of its
own (a second registry that goes stale), shows the chosen one's reference, and falls back to the
server's default if the call fails.

### 25.7 Removing a comparison

The remove control is a **sibling** of the list row, not inside it (a button inside a button is
invalid markup, and the browser's repair puts a destructive action where an "open" click lands),
dimmed until the row is hovered or focused. Confirmation is the shared `Notice` with a `confirm`
action: Cancel first and focused, Escape and the backdrop dismiss, both buttons disabled while the
request is in flight. It says what will go: the comparison, its trees, and typing data only it uses.

---

## 26. The frontend: marks and jumps

### 26.1 A found node flashes, then stays marked

A jump or a search lands the panel on the node, which **flashes five times** in magenta (`#d400ff`,
outside the blue→yellow ramp and the red of "not in the other tree"; the change draws the eye) and
then stays magenta. The panel header names it, "Found: 6555 ×"; × or Escape clears it, a new jump
moves it, and there is one mark across both panels. A fixed-length blink is wrong for someone, and
blinking past five seconds must be stoppable (WCAG 2.2.2). The library's default stays temporary
(`persistHighlight: false`); the app opts in.

### 26.2 The mark and the pin are one state

The mark is also the slice's `keep`, with one lifetime: set by a jump, moved by the next, cleared by
×, and kept through back, reset and focusing (the server answers whether the node is inside the new
root). Inside, the node stays drawn and marked; behind a wedge, the wedge is marked and the chip says
"Found inside: 6555 (in this subtree)"; outside the view, `markOffView` and "(outside this view)" with
nothing lit. A jump that takes the mark from the other panel takes it whole: highlight, chip and pin.

### 26.3 After every redraw the mark is re-placed by stored id, or removed

Graph ids are reassigned on every redraw (a resize, a layout switch, a re-slice, a label option), so
the highlight is held by stored id and re-placed against the drawn *tree*. It is never left where it
was. A move is **steady** (`highlightByNode(id, { flash: false })`); only an arrival flashes, decided
by one tested function, `markAction(prior, arrival, slice)`: flash a new arrival, move quietly when
**this** panel's slice changed, otherwise keep. A wedge carries the mark itself (the comparison
operator hands it to the clade presenter through `drawMarkWith`). `useSide` reports `markAt` only for
the slice that was asked with the current `keep`, so a new target is never paired with an old slice.
The mark survives turning the colouring off.

`code/bench/harness/check_marks.mjs` holds this: a seeded random walk over both panels (jump, search,
back, reset, expand, expand all, collapse all, clear) asserting after every step that the lit node is
the one the slice names, the chip agrees, and every jump and search *takes*.

### 26.4 A jump that cannot land says so in the panel

"*label* is not in *tree*. This panel has not moved." appears inside the panel that did not move, for
the menu's jump and for search alike (`jumpError`, `absentFrom`), not in a modal over both panels,
since the other panel may just have moved. It fades after six seconds. A **failed request** does not
fade: an error that vanished while the user looked at the other panel would never be seen. A landing
clears an earlier message in that panel.

### 26.5 Search both trees, merged by label

The search box queries each tree and merges the answers into one list keyed by label, with ✓ or ✗ per
side, so a name in one tree only is visible before it is picked. A side whose request failed reads
`?`, never ✗: "not in this tree" is a claim about the data. Picking a row jumps every panel that has
the name (through the menu's path) and flashes it there; a name found in both is marked in both.

### 26.6 Removing a pin keeps the picture

Clearing a mark does not re-fetch the view: the pinned slice is still a true summary of that root at
that budget, so only later navigation goes unpinned (unless the pinned request was still in flight).

---

## 27. The frontend: view options

### 27.1 Colour the trees by what the metric declares

The View menu's "Colour the trees by" offers exactly the comparison's metric's presentations plus
Nothing (§8.7), one at a time, each with its own legend. Branches with no counterpart are **red**
(`absentColor`) at the same width as the rest, and the legend always has a row for them ("Not in the
other tree"), in both panels: red because black is what an unstyled branch looks like, and a key that
comes and goes as you navigate cannot be learnt. Unmeasured branches are grey with their own row.

### 27.2 Wedge size: proportional, or logarithmic

The clade-shape operator takes `scale: "linear" | "log"` and `reference: "view" | "largest-drawn"`.
The app draws **linear against the largest wedge drawn** ("Wedge size: proportional"), so a clade
twice the size is twice as tall and the differences on screen use the full range; "logarithmic" is
the alternative (`ws=log`). The library's defaults stay `log` and `view`. The cost is stated: a
clade's drawn size depends on the view, so heights compare within one view, not across two; the
hover tooltip (`hoverCount`) gives the exact count. The maximum half-height is half a row, and
`fitRows` scales every wedge by one factor when rows are closer than that, so their proportions
survive and none overlaps. Length along the branch is fixed: a slice does not carry the depths of the
leaves it hides. The report rasterises the same DOM overlays, so it draws the wedges the screen draws.

### 27.3 Navigation order

"Largest subtrees first / Most different first" sets `order` (§13), written to the URL (`o=difference`)
when not the default and part of the slice cache key, since it is a different node set; the jump's
`around` slice carries it, so a jump lands in the order the panel is drawn in.

### 27.4 Tree order: order one tree to match the other

The right panel sorts each node's children by their counterparts' stored ids in the left tree
(`orderByKey` through the library's `ChildOrder`), unmatched children after the matched in their
usual order, while the left panel is drawn in stored pre-order. Pre-order is the one order the right
panel can know for counterparts the left panel does not draw (one folded into a wedge still has a
stored id). It changes only the drawing: no request, no cache key.

### 27.5 Branch lengths, written and scaled

"Branch lengths" (`bl=1`) turns on `BranchLengthPresenter`, which writes each branch's real length on
its horizontal stretch, to at most three decimals with trailing zeros dropped, and "<0.001" rather
than "0". A label is drawn only where its branch is wider than the text and it overlaps no other;
zooming reveals more. Visibility is decided per frame on the presenter's own canvas, because Sigma
draws an edge label only when both endpoints' labels are visible.

`LengthScale` (`linear` | `log`, `ls=log`), offered only for a phylogram, draws each branch as
`log(1 + length)` with positions still summed along the path, so the topology is unchanged. `log1p`
because it is defined at 0 and nearly linear for short branches; negative NJ lengths keep their sign.

### 27.6 A typing category's colour can be chosen

Click a legend swatch, pick a colour, and that category is drawn in it in both panels; "Reset colours"
gives the palette back. In the library a choice is an **override**, not a reassignment
(`CategoricalColorScale.setColor`/`clearColor`/`clearColors`): a chosen key keeps its palette slot, so
the others keep their colours. In the URL as `cc=<hex>.<category>`, colour first because a category
name may contain the separator. Applied on the native `change` event, not on every step of a drag, and
the view depends on a string key of the choices rather than on an options object that is new on every
navigation.

### 27.7 The headings

View options groups its settings under **Tree layout**, **Navigation order**, **Tree order**,
**Wedge size**, **Branch lengths**, and the colouring and isolate data. The isolate note says only
which column joined the table ("Matched to the leaves by the column …"); the counts are in the upload
panel and `/status`, where a bad column can still be changed.

---

## 28. The frontend: waiting and layout

### 28.1 Waiting looks like waiting

Every field that waits on the server says so: a shimmer bar (`.skeleton`) where a value will be, a
spinner beside words, both still under `prefers-reduced-motion`.

* A panel's **first** slice fills the panel ("Loading tree…"); a later slice keeps the tree drawn and
  puts a spinner in the corner note, since a veil on every click would flash.
* The header's metric summary distinguishes `undefined` (fetching, a shimmer) from `null` (none).
* The typing legend shows placeholder swatches until its first data, then keeps its swatches with
  "updating…".
* An upload pauses the form (inert and dimmed) until the comparison opens or fails, naming the stage
  (`uploadStage`); a comparison pending or running in the list has a spinner.

A placeholder stands only for something on its way: a failed slice shows its error, never a shimmer.

### 28.2 A re-root pauses the view

From the request until the new comparison opens or the build fails, both panels sit behind a veil
with a spinner and the build's status (`role="status"`), and the comparison view, View options and
Export carry the HTML **`inert`** attribute and are dimmed. One attribute rather than a disabled flag
threaded into every control, so a control added later is covered. Back and "Back to the previous
rooting" stay usable: leaving is not exploring. A failure lifts the veil and the chip says why.

### 28.3 Nothing on screen may resize the page

Two panels sharing an odd window width with a 1 px gap are each a fractional width, and Sigma sizes
its canvases in whole pixels, so the right panel overflowed by half a pixel; on Windows that brought
in a scrollbar, which made the width whole, which removed the scrollbar, every frame. Two guards, each
sufficient alone and kept so a change to one is not hidden by the other:

* **panels clip** (`.panel { overflow: hidden }`);
* **the page never scrolls** (`html, body { overflow: hidden }`, the app at `height: 100%`);
  everything that can grow scrolls in its own box.

The comparison tooltip flips to the other side of the node at an edge (`placeInside`). Menu notes wrap
at 380 px. `code/bench/harness/check_layout_stability.mjs` reproduces Windows scrollbars on any
machine (Chrome without `--hide-scrollbars`, overlay scrollbars disabled) and fails on any layout flip
or page scrollbar; it refuses to run, rather than pass, if scrollbars take no space.

---

## 29. Deployment

### 29.1 Docker Compose: seed, API, worker, web

`docker-compose.yml` at the repository root runs four services over one data volume: a one-shot seed
(`build-all --if-empty`, §23.1), the API, the worker, and nginx serving the built web app and
proxying `/api/v1/`. `deploy/README.md` is the operator's guide.

### 29.2 Settings in `.env`

Every setting a deployment chooses is a `${…}` placeholder in `docker-compose.yml`, set in a
git-ignored `.env` beside it (`.env.example` lists them all), the login settings included, so turning
on login never puts a secret into git. Placeholders rather than `env_file`, because
`PHYLODELTA_PORT` means the host port to compose and the listening port inside the image, and passing
all of `.env` would move the API off the forwarded port. An unset placeholder arrives as `""`, which
every setting reads as unset.

### 29.3 Threads and memory are the deployment's

* `PHYLODELTA_THREADS` is **2** in the deployment. The code's default is one per core, because a
  single researcher waiting on one upload is the common case; a shared server queues builds, where
  fewer threads per build is the efficient trade (two threads give 1.92× at 96% efficiency on the
  largest pair, ten give 4.00× at 40%). Memory barely depends on the thread count.
* `PHYLODELTA_METRIC_MEMORY` has no default and is set per machine (§8.5).

---

## 30. Release, checks and tools

### 30.1 One release version

`VERSION` at the root is the release, and every manifest and lockfile that carries a version says the
same (`code/{lib,web,bench}/package.json`, `code/package-lock.json`, `code/server/pyproject.toml`,
`uv.lock`). `scripts/version.py` checks them and `set X.Y.Z` writes them all. The library, web app and
server are developed and tested together, so a version per package would only let them drift.
`/health` reports the release as `version`, from the installed package's metadata, and the contract's
version as `api_version`, which a release leaves alone (§2.5).

### 30.2 Linters for bugs, not style

* **Ruff** with pyflakes and bugbear (`F`, `B`) over every Python file (`ruff.toml` at the root).
  `B008` is off: `Depends()` in a signature is FastAPI's idiom. `zip()` is called with `strict=True`
  wherever the inputs are aligned by construction, so a misalignment fails rather than dropping the
  tail.
* **oxlint**'s correctness rules plus React's rules of hooks over the library, the app and the bench
  (`code/.oxlintrc.json`). `exhaustive-deps` is off: it asks for each object an effect reads, compared
  by identity, which is the shape of re-render loops. Two React Compiler rules and two unicorn style
  rules are off for patterns the code uses deliberately. oxlint rather than ESLint because
  typescript-eslint cannot load TypeScript 7.
* No formatter: it would rewrite most files and change no behaviour.

### 30.3 Commit hooks, and a smoke test of the deployment

`.pre-commit-config.yaml` runs the two linters, the typecheck, the release version and its script's
tests, actionlint, zizmor and shellcheck, and the usual hygiene (merge markers, malformed
YAML/TOML/JSON, private keys, files over 1 MB, whitespace). ~4 s. The test suites and the package check
run before a push.

`scripts/container-smoke.sh` starts the Compose stack under its own project, ports and volume and
checks that the API and the worker each load the native extension, `/health` reports `VERSION`, every
listed metric is available, nginx serves the app with the intended caching, falls back to it for a
client route, answers an unknown API path with JSON and proxies `/api/v1/`, and that a comparison
uploaded through the proxy (with a non-default key column) is computed by the worker for every metric,
joins its table, slices and deletes. A build-only check would pass an image whose native extension and
TreeDiff failed to build: the image is built to *succeed* without its fast paths, and the code would
then fall back silently, 17× slower to parse and missing metrics.

CI pins actions to commit SHAs, checks out without a token, and gives every job a timeout.

### 30.4 Checks that drive the real system

| tool | what it checks |
|---|---|
| `server/tools/validate_navigation.py` | every wedge expanded and every leaf jumped both ways, against the real route functions (§14.3) |
| `server/tools/use_case.py` | every number of the paper's *Vibrio* use case (Supplementary Section S7), from the trees and the export in `datasets/`; its output is `code/bench/results/use_case.json` |
| `server/tools/simulate_usage.py` | the API over HTTP as the frontend uses it, mostly what a client can get wrong: budget and root boundaries, refusals including path traversal in a tree id, an upload through to *ready* and sliceable, bad uploads (a non-binary tree among them), delete and double delete, concurrent slices |
| `bench/harness/check_marks.mjs` | the mark invariant over a random walk (§26.3) |
| `bench/harness/check_layout_stability.mjs` | no layout flip and no page scrollbar with real scrollbars (§28.3) |
| `bench/harness/measure_requests.mjs` | requests and waits per navigation step at an emulated latency |

An assertion encodes the promise, not the last bug: the upload check requires *ready*, not a terminal
state, and the jump check requires the `min_leaves` floor, not more than one leaf.

### 30.5 The user guide's videos

`docs/web-app-guide.md` shows each video as an animated WebP linked to its MP4, because GitHub plays
no video inside a Markdown page and an animated image plays in place. WebP rather than GIF: GIF's 256
colours band the gradients, and at the same settings it is 3.2× larger. `harness/docs_webp.py` makes
each at 960 px and 6 fps, lowering the quality until it fits the 1 MB commit limit, with Pillow
(Homebrew's ffmpeg has no WebP encoder). `record_docs_videos.mjs` records the scripted videos with
Playwright's own Chromium and calls it after each MP4.

---

## References and provenance

Where every algorithm and every implementation came from. Bibliographic details are taken from the
reference list of Branco et al. (2024) where it cites them, and verified against Crossref otherwise.

### Algorithms

| what | source | used here |
|---|---|---|
| **Robinson-Foulds distance** | Robinson, D.F.; Foulds, L.R. *Comparison of phylogenetic trees.* Math. Biosci. **1981**, 53, 131–147. doi:10.1016/0025-5564(81)90043-2 | the `rf` metric (§9.1) |
| **Weighted RF (wRF)** | Robinson, D.F.; Foulds, L.R. *Comparison of weighted labelled trees.* Combinatorial Mathematics VI, Springer **1979**, 748, 119–126 | not a metric here; TreeDiff's variant, built with `double` (§9.1) |
| **Linear-time RF** | Day, W.H. *Optimal algorithms for comparing trees with labeled leaves.* J. Classif. **1985**, 2, 7–28 | the interval encoding (§3.2) and the interval test cross-checking `rf` (§9.1) |
| **RF over succinct representations** | Branco, A.P.; Vaz, C.; Francisco, A.P. *Computing RF Tree Distance over Succinct Representations.* Algorithms **2024**, 17, 15. doi:10.3390/a17010015 | **the reference this backend follows**: node identity, the interval encoding, the succinct store, the LCA formulation (§5.3) |
| **Triplet distance** | Critchlow, D.E.; Pearl, D.K.; Qian, C. *The triples distance for rooted bifurcating phylogenetic trees.* Syst. Biol. **1996**, 45, 323–334. doi:10.1093/sysbio/45.3.323 | the `triplet` metric (§9.3) |
| **Maximum agreement subtree** | Steel, M.; Warnow, T. *Kaikoura tree theorems: Computing the maximum agreement subtree.* Inf. Process. Lett. **1993**, 48, 77–82. doi:10.1016/0020-0190(93)90181-8 | the `mast` metric (§9.4) |
| **rSPR as a maximum agreement forest** | Bordewich, M.; Semple, C. (2005): for rooted trees rSPR = MAF − 1. Algorithms for the forest: Whidden, Beiko & Zeh | the `spr` metric (§9.5) |
| **Succinct trees / balanced parentheses** | Navarro, G. *Compact Data Structures: A Practical Approach.* CUP **2016**; Navarro, G.; Sadakane, K. *Fully Functional Static and Dynamic Succinct Trees.* ACM Trans. Algorithms **2014**, 10, 1–39 | the succinct store (§5.2) |
| **Best corresponding node and its similarity** | **the reference for the measure**: Munzner, T.; Guimbretière, F.; Tasiran, S.; Zhang, L.; Zhou, Y. *TreeJuxtaposer: Scalable Tree Comparison using Focus+Context with Guaranteed Visibility.* ACM Trans. Graph. **2003**, 22(3), 453–462. doi:10.1145/882262.882291. §3 defines the similarity of two nodes as \|L(A) ∩ L(B)\| / \|L(A) ∪ L(B)\| over their leaf sets, and a node's BCN as the node of the other tree maximising it | the shared correspondence (§7) |
| **Jaccard gradient + best corresponding node, in a browser** | **Phylo.io's approach, adopted here**: Robinson, Dylus & Dessimoz (2016), implementation in `phylo-io/src/worker_bcn.js`. The paper attributes the score to TreeJuxtaposer (and to Bremm et al. 2011, *Interactive visual comparison of multiple trees*, IEEE VAST, 31–40); the code is exact Jaccard over 10 MinHash/LSH candidates | the similarity gradient (§7.1) |

### Implementations used

| software | role here | origin | licence |
|---|---|---|---|
| **TreeDiff** | run as separate programs, never linked; pinned to commit `1fa132a` in `native/build_treediff.sh`, with its vendored sdsl-lite as a pinned submodule | `github.com/pedroparedesbranco/TreeDiff`, the reference implementation of Branco et al. (2024) | **GPL-3.0** |
| `rf_postorder` | the `rf-treediff` metric (§9.2) | TreeDiff | GPL-3.0 |
| `trip_sht` | the `triplet` metric's distance; `trip_sht_nodes`, patched here to write per-node counts, is its program (§9.3) | TreeDiff | GPL-3.0 |
| `rf_day` | **not used**: returns 11,831 comparing a tree with itself (§9.1) | TreeDiff | GPL-3.0 |
| **sdsl-lite v3** | the succinct store's primitives (§5.2) | `github.com/xxsds/sdsl-lite` | **BSD-3-Clause** |
| **sdsl-lite** (original) | what TreeDiff vendors; not used by this project's code | Gog, S.; Beller, T.; Moffat, A.; Petri, M. *From Theory to Practice: Plug and Play with Succinct Data Structures.* SEA **2014**. `github.com/simongog/sdsl-lite` | **GPL-3.0** |
| **rspr** | the `spr` metric, run as a separate program (§9.5); pinned to commit `4530e11` (v1.3.1) in `native/build_rspr.sh` | `github.com/cwhidden/rspr`, by C. Whidden | **GPL-3.0** |
| **phangorn** (R) | the test oracle for `mast` (`tools/mast_phangorn.R`, §9.4) | CRAN | GPL |
| **Phylo.io** | the comparison target this project is measured against | Robinson, O.; Dylus, D.; Dessimoz, C. *Phylo.io: Interactive Viewing and Comparison of Large Phylogenetic Trees on the Web.* Mol. Biol. Evol. **2016**. doi:10.1093/molbev/msw080 | — |
| `phylodiff` | examined and **not used**: its RF is incorrect (§9.1) | — | — |

### Data

| dataset | origin |
|---|---|
| vibrio / clostridium trees and isolate metadata | **EnteroBase**: Zhou, Z.; Alikhan, N.F.; Mohamed, K.; et al. *The EnteroBase user's guide…* Genome Res. **2020**, 30, 138–152 |
| goeBURST trees (out of scope, §4.5) | Francisco, A.P.; Bugalho, M.; Ramirez, M.; Carriço, J.A. *Global optimal eBURST analysis of multilocus typing data using a graphic matroid approach.* BMC Bioinform. **2009**, 10, 152 |

### What is adopted from Phylo.io, and what is not

**The per-clade similarity used here is Phylo.io's approach**: score each clade by the maximum
Jaccard overlap of its leaf set against clades of the other tree, and colour by that score. It was
taken from Phylo.io, not arrived at independently. **The measure is not Phylo.io's own**:
TreeJuxtaposer (Munzner et al. 2003, §3) defines both the score and the best corresponding node, and
the Phylo.io paper cites it. Cite TreeJuxtaposer for the measure and Phylo.io for the browser approach
this project is measured against.

Their implementation, `phylo-io/src/worker_bcn.js:89-135`:

    var matches = target_forest.query(node.min_hash, 10)   // MinHash/LSH -> 10 candidates
    var inter   = Array.from(r).filter(x => l.has(x)).length
    var union   = [...new Set([...l, ...r])].length
    var jj      = inter / union
    if (jj > max_jacc) { max_jacc = jj; BCN = e }

What is contributed here is not the measure but **how and where it is computed**:

| | Phylo.io | here |
|---|---|---|
| candidate set | **approximate**: MinHash/LSH retrieval of the 10 nearest | **exact**: every clade of the other tree, with an exact pruning bound (§7.3) |
| method | JavaScript `Set` intersection per candidate | integer arithmetic over contiguous leaf ranges (§7.3) |
| when | in the browser, at view time, in a worker | **once, offline**, in the worker |
| result | held in the page | stored positionally and served sliced (§7.5, §12.1) |

The approximation is not a defect on their part: it is forced by searching in a browser while the
user waits. It is the constraint this project removes by moving the work offline, the same argument as
§11.1 for topology.

### Licensing position

This repository is **MIT**. TreeDiff, rspr and the original sdsl-lite are **GPL-3.0**; linking any of
them into a distributed work makes the combined work GPL-3.0.

* **TreeDiff and rspr run only as separate programs.** Running a program creates no combined work.
  The deployment image ships their binaries, and `deploy/README.md` says to offer their source with a
  distributed image.
* **No GPL-3.0 source is vendored or linked.** The native extension builds against **sdsl-lite v3
  (BSD-3-Clause)**, and the operations TreeDiff added to sdsl's header are reimplemented from stock
  primitives rather than copied. The `trip_sht` patch is applied at build time to TreeDiff's own
  source, which stays a separate program.

Relicensing the backend GPL-3.0 and vendoring directly would be less work and may suit a PHYLOViZ
merge; it was not taken because it forecloses options for a few hours' saving.
