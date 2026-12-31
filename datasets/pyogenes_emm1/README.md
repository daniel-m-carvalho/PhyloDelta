# Streptococcus pyogenes emm1

265 invasive *Streptococcus pyogenes* emm1 isolates, typed at 1,249 core loci,
as two trees built from the same isolates by very different routes:

- **UPGMA** over the allelic profiles, which is clustering on allelic
  differences and nothing more;
- **FastTree**, an approximately-maximum-likelihood phylogeny over the
  sequences of the same loci.

The pair is the second use case of the PhyloDelta application note
(supplementary §S8): it asks how far a dendrogram over allele counts and a
phylogeny over the sequences agree about the same isolates, and the lineage
labels say which parts of the disagreement matter epidemiologically.

Shared by Mário Ramirez (Faculdade de Medicina, Universidade de Lisboa) and
included here with his permission. The isolates are those of

> Gouveia C, Bajanca-Lavado MP, Mamede R, Araújo Carvalho A, Rodrigues F,
> Melo-Cristino J, et al. Sustained increase of paediatric invasive
> *Streptococcus pyogenes* infections dominated by M1UK and diverse emm12
> isolates, Portugal, September 2022 to May 2023. *Euro Surveill.*
> 2023;28:2300427. doi:10.2807/1560-7917.ES.2023.28.36.2300427

Cite that paper if you use the data.

## The files

| File | What it is |
|---|---|
| `emm1-fasttree.nwk` | The FastTree tree. Unrooted (three children at its root) and not fully resolved: 9 polytomies, the largest over 42 children. |
| `emm1-upgma.nwk` | The UPGMA tree over the allelic profiles. Rooted and binary; branch lengths are allelic differences. |
| `emm1-lineages.tsv` | One row per isolate: `FILE` (the leaf label), `Lineage`, `speC` and `M1UK_SNP_count`. Lineages are M1DK (99 isolates), M1global (69), M1UK (61), Portugal (30), M1inter (4), M1UK (23 SNPs) (1) and MGAS5005 (1). |
| `emm1-cgmlst-profiles.tsv` | The cgMLST allelic profiles the UPGMA tree was built from, for anyone who wants to cluster them another way. Pairs differ by 0 to 76 alleles. |

The leaf labels are the same 265 in both trees and in both tables, so no
reconciliation is needed: PhyloDelta compares all 265.

## Trying it

These are **not** demo species, so `phylodelta build-all` ignores this folder
(see `code/server/src/phylodelta/catalogue.py`); the pair is meant to be uploaded.
In the web app, upload `emm1-fasttree.nwk` and `emm1-upgma.nwk` with
`emm1-lineages.tsv` as the isolate data, and choose `FILE` under **Column with
the leaf names**: the table has no `ST` column, so nothing is chosen for you.
Then choose a metric. A comparison is made by one metric, so upload the pair
again for each of the others.

The upload is refused the first time, because the FastTree tree is not binary,
and reports what it found: 9 polytomies, the largest with 42 children. Ask for
them to be resolved and PhyloDelta pairs the children under zero-length
branches, marks the 53 nodes it added, draws them grey, and leaves them out of
the RF it shows. It also roots the FastTree tree on its longest branch, adding
one more branch that the file does not state.

On release 0.4.0 the comparison reads: RF 302 of a maximum 472 over the
branches the two files state (352 with the added ones), normalised triplet
distance 0.423, a maximum agreement subtree of 46 leaves (219 of the 265 move)
and a rooted SPR distance between 53 and 159 over 160 blocks. The two trees
agree on some lineages and not others: the 88 isolates at 23 or more M1UK SNPs
are one branch of both trees, while M1UK itself and M1global are a branch of
neither.
