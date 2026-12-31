# Using the web app

PhyloDelta shows two trees side by side, the **left** and the **right** tree, coloured by how much
they agree. This guide walks through every task, each with a short video. For what the colours and
shapes mean, see [Reading a comparison](reading-a-comparison.md).

> Each picture plays by itself. Click it for the full-quality video.

## Contents

1. [Upload two trees](#1-upload-two-trees)
2. [Open a comparison](#2-open-a-comparison)
3. [Navigate a tree](#3-navigate-a-tree)
4. [Search for a leaf](#4-search-for-a-leaf)
5. [Find a leaf in the other tree](#5-find-a-leaf-in-the-other-tree)
6. [View options](#6-view-options)
7. [Isolate data](#7-isolate-data)
8. [Export a report](#8-export-a-report)
9. [Re-root a tree](#9-re-root-a-tree)
10. [Remove a comparison](#10-remove-a-comparison)

---

## 1. Upload two trees

[![Uploading two trees](videos/01-upload.webp)](videos/01-upload.mp4)

On the home page, under **New comparison**:

1. Drop a Newick file (`.nwk`, `.newick`, `.tree`) on **Left tree** and another on **Right tree**,
   or click them to choose a file.
2. *Optional:* **Isolate data**, a table (`.tsv` or `.csv`) describing the isolates behind each
   leaf (source, country, year…). Keep **One table for both trees** ticked when both trees are the
   same organism; untick it to give each tree its own table. Below the tables, **Column with the
   leaf names** lists their columns (with two tables, the columns both have): choose the one whose
   values are the trees' leaf names. `ST` is chosen for you when the tables have it; otherwise you
   must choose before uploading.
3. *Optional:* a **Name** for the comparison (by default, the two file names), and the **Left
   species** / **Right species**. Naming the species lets the result say whether matching leaf names
   really are the same organisms. Sequence types are numbered per species, so across species the same
   number is a coincidence.
4. Choose the **Metric**: Robinson-Foulds, Triplet, MAST (maximum agreement subtree), SPR (subtree prune and regraft), and any
   other this server offers. A comparison is made by one metric; to see the same trees by another, upload them again
   with it. Under the choice, "Computed as in…" says where the metric's computation comes from.
   MAST adds seconds on trees of tens of thousands of leaves; a pair too large for the server's
   memory budget is declined, and the list says why.
5. Click **Upload and compare**.

The comparison is computed on the server in the background. Beside a spinner, the panel shows
**Uploading the trees…**, **Queued — waiting for a worker…**, then **Computing the comparison…**,
and opens the comparison when it is ready. The form is paused (dimmed) meanwhile. Large trees can take minutes. You can leave
the page and come back: the comparison appears in your list when it is done. If one of several
metrics could not be computed, the panel says which and why; the rest of the comparison is still
usable.

PhyloDelta compares rooted binary trees. If either file has a **polytomy** (a node with more than
two children), the panel stops and says how many each tree has and the largest, then asks **Do you
want to continue?** **Resolve and continue** resolves each polytomy with zero-length branches and
computes the comparison without uploading the files again. **Cancel** closes the question, and the comparison is not computed. The nodes added
are drawn dark grey, and differences inside a resolved polytomy have no meaning
([Reading a comparison](reading-a-comparison.md#colours)). A file whose root has three children is
the unrooted form, and it is rooted on its longest branch without asking. That node is grey too.

## 2. Open a comparison

[![Opening a comparison](videos/02-open-comparison.webp)](videos/02-open-comparison.mp4)

**Your comparisons**, on the home page, lists every comparison you have, with how many leaves the two
trees share and which metrics were computed. Click one to open it. **← Back** (top right) returns to
the list.

The address in your browser's bar always names what is on screen, including how far you have
navigated and the view options. Bookmark it, refresh, or send it to someone, and the same view opens.

## 3. Navigate a tree

[![Navigating a tree](videos/03-navigate.webp)](videos/03-navigate.mp4)

A tree too large to draw whole is shown as a summary: groups of leaves are drawn as **triangles**
(wedges). A triangle's height is in proportion to the leaves it holds, measured against
the largest triangle on screen, which is always full height, so the same subtree can look smaller
beside a bigger one. Hover over a triangle for its exact number of leaves. **View options → Wedge
size → Logarithmic** draws the heights by log₂ of the count instead, so small subtrees stay visible.
Which groups are opened first is the **Navigation order** option: the largest, or the ones the two trees
disagree on most. You go deeper by opening them.

- **Zoom and move:** scroll to zoom, drag to move, in either panel. This only enlarges what is
  already drawn. Once a panel is zoomed or moved, a small **fit** button (four corners) appears in
  its outer top corner, top-left on the left panel and top-right on the right. Click it to put that
  tree back to fit its panel.
- **Open a wedge:** right-click a triangle, then **Expand this wedge**. The panel then shows that
  subtree alone, in more detail. On any other internal point, the same menu offers **Focus this
  subtree**.
- **Go back:** right-click empty space, then **Go back** (one level out), or **Reset to the whole
  tree**.
- **Expand all / Collapse all** (right-click empty space): draw every leaf of what is on screen, or
  fold it to its outline. "Expand all" is offered only when the result is small enough to draw.
- **Select, then act:** click a node to select it ("node … selected" appears in the header), then
  right-click anywhere in that panel to act on it, which is handy for nodes too small to hit.
- **Re-root:** right-click a node, then **Re-root here** ([section 9](#9-re-root-a-tree)).

The header above each panel says **showing N of M leaves**: N drawn, M in the part of the tree on
screen, and how many are folded into triangles.

## 4. Search for a leaf

[![Searching for a leaf](videos/04-search.webp)](videos/04-search.mp4)

Type a leaf's name in **Find a node by name** above the panels. In the demo trees the names are
sequence types, e.g. `1203`. Results appear as you type, the exact name first, then names that start
with it, with ✓ or ✗ for each tree:

```
Name        Left  Right
1203         ✓     ✓
12030        ✓     ✗
```

Click a result. Each panel that has the leaf moves to it and marks it (it blinks, then stays
highlighted). A panel whose tree does not have it stays where it is and says so in a short message
that fades after a few seconds.

## 5. Find a leaf in the other tree

[![Finding a leaf in the other tree](videos/05-find-in-other-tree.webp)](videos/05-find-in-other-tree.mp4)

Right-click a leaf in one panel, then **Find this leaf in the other tree**. The other panel moves to
the same leaf, shown with enough of its surroundings to read, and marks it. The header names it:

- **Found: 1203**, the leaf itself is drawn and marked.
- **Found inside: 1203 (in this subtree)**, the leaf is inside a triangle too large to open at this
  level of detail. The triangle that holds it is marked; open it to reach the leaf.
- **Found: 1203 (outside this view)**, you have moved to a part of the tree that does not contain
  it. Go back to see it again.

The mark stays until you clear it with **×** on the chip, or **Esc**.

## 6. View options

[![View options](videos/06-view-options.webp)](videos/06-view-options.mp4)

**View options** (top right) holds every display setting:

| Option | What it does |
|---|---|
| **Colour the trees by** | Only the colourings the comparison's metric offers, one at a time, plus **Nothing** (the trees in black). Robinson-Foulds: **Divergence**, how much each branch disagrees, on the branches. Triplet: **Triplets grouped alike**, the share of the groups of three leaves below each branch that both trees arrange the same way. MAST: **Share of each subtree kept**, on the branches, or **Kept or moved**, on the leaves ([below](#moved-leaves)). SPR: **How intact each subtree is**, on the branches, or **Largest block, moved together or moved alone**, on the leaves. A grey branch has nothing to measure (a single leaf, or under Triplet a branch with two leaves below it). See [Reading a comparison](reading-a-comparison.md). |
| **Colour the divergence on: Branches / Wedges** | With a colouring on the branches: put the colour on the branches, or on the collapsed triangles. |
| **Isolate data** | A bar on each leaf counting its isolates ([section 7](#7-isolate-data)). |
| **Wedge sizes** | Label every triangle with its number of leaves. |
| **Branch lengths** | Write each branch's length beside it, where there is room. Zoom in to see more. |
| **Tree layout: Cladogram / Phylogram** | Cladogram: positions by depth, to read the shape. Phylogram: positions by branch length, to read distance. |
| **Branch length scale: Linear / Logarithmic** | Phylogram only. Logarithmic draws each branch as log(1 + length), so a few very long branches no longer squash the rest. Labels still show the real length. |
| **Navigation order: Largest subtrees first / Most different first** | Where the detail goes. Largest first opens the biggest subtrees. Most different first opens the subtrees the two trees disagree on most, so a divergent subtree the other order leaves folded is drawn. Fetches the trees again. |
| **Wedge size: Proportional / Logarithmic** | How a triangle's height follows its leaves: in proportion, against the largest triangle on screen, or by log₂ of the count. Only the drawing changes. |
| **Tree order: Order to match the other tree** | Puts each node's children in the order of their counterparts in the other tree, so shared subtrees line up across the two panels. The left tree is then drawn in its file's order. Only the drawing changes: no clade or value moves. |

### Moved leaves

A comparison by **MAST (maximum agreement subtree)** shows **Moved leaves N of M** in the top bar, and offers two
colourings. **Share of each subtree kept** colours each branch from blue (all of its leaves kept) to
yellow (all moved). **Kept or moved** paints each **leaf** by whether it is in the *maximum
agreement subtree*, the largest set of leaves both trees arrange in exactly the same way:

- **blue**: in the agreement subtree, placed the same in both trees;
- **yellow**: moved, placed differently;
- **red**: not in the other tree.

A triangle is yellow if it holds any moved leaf; hover over it for "N of M leaves: moved". The
branches are black while this is on, and the panel legend changes to match.

The demo has one comparison per metric, all of the same two vibrio trees: by Robinson-Foulds, MAST,
SPR and Triplet.

## 7. Isolate data

[![Isolate data](videos/07-isolate-data.webp)](videos/07-isolate-data.mp4)

When a tree has isolate data, turn on **View options → Isolate data**. Each leaf gets a bar whose
length is its number of isolates, split into colours by a column of the table:

- **Colour by:** choose one or more columns (e.g. Source Niche, Country).
- **Bar length:** Logarithmic (default, since counts vary a lot) or Linear.
- **Change a colour:** click a colour square in the legend and pick a new colour. **Reset colours**
  restores the originals. Chosen colours are kept in the page address, so they survive a refresh and
  appear in exported reports.

A leaf with no bar has no isolate data. "(not recorded)" counts isolates with an empty value in that
column.

The **Isolate data** entry in View options names the column the leaves were matched by. How each
uploaded table matched its tree — how many rows were joined, how many name no leaf (with examples)
and how many leaves have no rows — is shown in the upload panel when the comparison is ready. If no
value in the chosen column names a leaf, usually because the wrong column was chosen, the table is
not used and a line above the trees says so. Upload the comparison again with the right column.

## 8. Export a report

[![Exporting a report](videos/08-export.webp)](videos/08-export.mp4)

**Export** (top right) produces a report of the comparison: its scores, what the colours mean, and,
if you keep **Include the two trees as they look now** ticked, pictures of both panels exactly as you
have them. Choose **HTML** (selectable text, full-size pictures), **PDF** (for printing or attaching)
or **PNG** (one image, for slides).

## 9. Re-root a tree

[![Re-rooting a tree](videos/09-reroot.webp)](videos/09-reroot.mp4)

Right-click a node, then **Re-root here**, to root this tree on the branch above the node, at its
midpoint. This **builds a new comparison and recomputes every metric**, as an upload does: seconds
for a few thousand leaves, minutes near 500,000. While it builds, the current comparison stays on
screen but paused: the panels show the build's progress, and they, the search and View options
cannot be used. **Back** still works. The new one opens when it is ready, with the number before
re-rooting beside the new one. The current comparison is kept and marked *superseded*,
unless you tick **Replace this comparison** in the dialog. Not offered on the root or on a child
of the root, which would give the same branches.

## 10. Remove a comparison

[![Removing a comparison](videos/10-remove.webp)](videos/10-remove.mp4)

In **Your comparisons**, the **×** beside a comparison removes it, with the trees and isolate data
that only it was using, after asking you to confirm. Trees another comparison still needs are kept.
This cannot be undone.
