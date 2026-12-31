"""Running an uploaded comparison.

Uploads write a `pending` row and stop. This is what picks it up: claim a
job, ingest its two trees and any typing data, compute the pair, mark it ready
or failed. It is the other half of the 202.

**It calls the same pipeline the CLI does** (`ingest_tree_file`,
`compute_pair`): an upload and a catalogue tree must be canonicalised, stored
and compared identically.

**Failure is a recorded status, not a crash.** Everything below runs inside one
`try`, and anything raised becomes `failed` with the reason on the row. A
worker that dies instead of recording is handled a level up, by the lease in
`db.jobs`.
"""

from __future__ import annotations

import threading
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from .. import config, db, rerooting, retention, uploads
from ..db import jobs as queue
from ..isolates.ingest import JoinReport, ingest_table
from ..isolates.schema import DEFAULT_KEY_COLUMN
from ..isolates.table import TableRejected
from ..trees.normalise import NotRootedBinary, Polytomies, RerootRefused, reroot
from ..trees.store import TreeReader
from .pipeline import NotComparable, compute_pair, ingest_tree_arrays, ingest_tree_file, load_metrics

#: What a worker computes for an uploaded pair. RF is the headline number; the
#: correspondence gradient that drives the colouring is computed once per pair
#: regardless of which metrics run.
DEFAULT_METRICS = ["rf"]


@dataclass(frozen=True, slots=True)
class ComparisonBuilt:
    """What one finished comparison leaves the caller needing to know.

    The dataset ids let the caller remove both stores if the comparison was
    deleted mid-build; the per-metric outcome is known here but reported there.
    """

    datasets: tuple[str, str]
    #: Requested metrics that produced nothing, as ``{name: reason}``.
    metrics_failed: dict[str, str] = field(default_factory=dict)
    #: Per side, how its isolate table met its tree.
    isolate_report: dict[str, dict] = field(default_factory=dict)


class TreeRejected(Exception):
    """An uploaded tree the store cannot take, named the way the user knows it.

    The message names the side and file, e.g. "the left tree (aureus.nwk)", and
    what to do, rather than a pre-order index. ``polytomies`` is set when
    resolving them would let it through: per side, what that tree has.
    """

    def __init__(self, message: str, polytomies: dict[str, dict] | None = None) -> None:
        super().__init__(message)
        self.polytomies = polytomies


def polytomy_message(found: dict[str, tuple[str, dict]]) -> str:
    """What the uploader is asked before polytomies are resolved: ``{side: (file, report)}``."""
    trees = " ".join(
        f"The {side} tree ({name}) has {report['count']} "
        f"{'polytomy' if report['count'] == 1 else 'polytomies'} "
        f"(the largest with {report['largest']} children)."
        for side, (name, report) in found.items()
    )
    return (
        f"{trees} PhyloDelta compares rooted binary trees. We can resolve them with "
        "zero-length branches, but differences inside them are then arbitrary, and "
        "SPR, MAST and triplet distances will be inflated. The RF shown leaves the "
        "added branches out."
    )


@contextmanager
def _heartbeat(comparison_id: str, worker: str):
    """Refresh the lease while the job runs.

    On a thread because the work is one long blocking call — correspondence on
    a 500k-node pair is tens of seconds with the GIL released — and a lease
    that is only refreshed between steps would expire inside the longest step,
    which is the one most likely to be running when a worker dies.
    """
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(queue.HEARTBEAT_SECONDS):
            try:
                queue.heartbeat(comparison_id, worker)
            except Exception:
                # A failed heartbeat is not a reason to abandon work that is
                # otherwise fine; at worst the lease expires and the job is
                # retried.
                pass

    thread = threading.Thread(target=beat, name=f"heartbeat-{comparison_id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


def _requested(record) -> list[str]:
    """The metrics this comparison was uploaded with, if any were named."""
    return [name.strip() for name in (record.metrics or "").split(",") if name.strip()]


def run_comparison(
    comparison_id: str, metrics: list[str] | None = None
) -> ComparisonBuilt:
    """Do the work for one claimed comparison. Raises on failure.

    Returns the two dataset ids it built, so the caller can clean them up if the
    comparison was deleted while this was running, and any metric that was asked
    for and produced nothing, so the caller can record why.
    """
    store = Path(config.STORE_DIR)
    record = db.comparison_by_id(comparison_id)
    if record is None:
        raise RuntimeError(f"comparison {comparison_id} vanished after being claimed")

    directory = uploads.uploads_dir() / comparison_id
    manifest = uploads.read_manifest(directory)
    files = manifest["files"]
    owner = record.owner_id

    # --- trees ---------------------------------------------------------
    leaves: dict[str, tuple[str, ...]] = {}
    derived = manifest.get("derived")
    # Both trees are read before refusing for polytomies, so the uploader is
    # asked once about everything there is to resolve.
    refused: dict[str, tuple[str, dict]] = {}
    for role, dataset_id, species in (
        ("left_tree", record.left_id, manifest.get("left_species", "")),
        ("right_tree", record.right_id, manifest.get("right_species", "")),
    ):
        db.set_dataset_status(dataset_id, db.DatasetStatus.INGESTING)
        path = directory / files[role]["path"]
        common = {
            "trees_dir": store / "trees",
            "dataset_id": dataset_id,
            "owner_id": owner,
            "species": species,
            "method": "",
            "display_name": Path(files[role]["original_name"]).stem,
            "source_name": files[role]["original_name"],
        }
        try:
            if path.is_dir():
                # A re-root's stored tree, linked into the bundle: read
                # back, re-rooted if it is the side asked for, and stored as
                # arrays. A refusal only the whole tree can see — too deep —
                # is a definite answer, like a tree that is not binary.
                stored = TreeReader(path)
                arrays = stored.to_arrays()
                carried = stored.meta
                if derived and role == f"{derived['side']}_tree":
                    arrays = reroot(arrays, derived["node"])
                    # The root is now the user's, and the grey is what the
                    # re-root left of it; what the file had stays as it was.
                    carried = replace(
                        carried,
                        resolved_root=False,
                        added_nodes=0 if arrays.added is None else int(arrays.added.sum()),
                    )
                ingested = ingest_tree_arrays(arrays, carried=carried, **common)
            else:
                ingested = ingest_tree_file(
                    path=path, resolve_polytomies=record.resolve_polytomies, **common
                )
        except Polytomies as exc:
            refused[role.split("_")[0]] = (files[role]["original_name"], exc.report.as_json())
            continue
        except RerootRefused as exc:
            raise TreeRejected(f"The re-root was not possible: {exc}") from exc
        except NotRootedBinary as exc:
            side = role.split("_")[0]
            raise TreeRejected(
                f"The {side} tree ({files[role]['original_name']}) was not accepted: {exc}"
            ) from exc
        leaves[role.split("_")[0]] = ingested.leaf_labels
    if refused:
        raise TreeRejected(
            polytomy_message(refused),
            polytomies={side: report for side, (_, report) in refused.items()},
        )

    # --- typing data ---------------------------------------------------
    # Keyed by the tree's dataset id, not by species. A species is a global
    # name and there is only one of each; an uploaded table belongs to one
    # uploaded tree, and two users may both upload "salmonella". The id is
    # already unique and already owned.
    #
    # A shared table is joined to each tree and stored once per tree: the two
    # trees' leaves differ, so the two joins report different unmatched rows,
    # and the lookup is by dataset id.
    #
    # A table that matches no leaf, or cannot be read, is reported on its side
    # and not stored; the comparison carries on. The trees are good, and the
    # minutes of correspondence ahead should not be thrown away for a wrong
    # column choice the user can fix by uploading again.
    keys = manifest.get("isolate_keys", {})
    shared = manifest.get("shared_isolates", False)
    report: dict[str, dict] = {}
    if derived:
        # A re-root: the bundle carries no table — the original's was
        # discarded once it was built — but names the isolate stores to
        # copy. They are keyed by leaf label, which a re-root does not change.
        report = rerooting.copy_isolates(
            store, derived, {"left": record.left_id, "right": record.right_id}, owner
        )
    for side, role, dataset_id in (
        ("left", "left_isolates", record.left_id),
        ("right", "left_isolates" if shared else "right_isolates", record.right_id),
    ):
        if role not in files:
            continue
        key_column = keys.get(role, DEFAULT_KEY_COLUMN)
        try:
            meta, joined = ingest_table(
                dataset_id,
                directory / files[role]["path"],
                store / "isolates" / dataset_id,
                key_column,
                leaves=leaves[side],
                # What the user called it, not the bundle's role name.
                source_name=files[role]["original_name"],
            )
        except TableRejected as exc:
            report[side] = JoinReport(key_column=key_column, error=str(exc)).as_json()
            print(f"    {side} isolate data not used: {exc}", flush=True)
            continue
        report[side] = joined.as_json()
        db.register_dataset(
            dataset_id=f"isolates-{dataset_id}",
            owner_id=owner,
            kind=db.DatasetKind.ISOLATES,
            display_name=f"{Path(files[role]['original_name']).stem} isolates",
            store_path=f"isolates/{dataset_id}",
            source_name=meta.source,
        )

    # --- the comparison -------------------------------------------------
    # The row first: the comparison was uploaded asking for these, and a worker
    # started with a different flag must not silently compute something else.
    # An explicit argument still wins, which is what lets a rebuild ask for one.
    wanted = list(metrics or _requested(record) or DEFAULT_METRICS)
    manifests, loaded = load_metrics(wanted)
    computed = compute_pair(
        store, record.left_id, record.right_id, wanted, manifests=manifests, loaded=loaded
    )
    for line in computed.report_lines:
        print(line, flush=True)
    return ComparisonBuilt(
        datasets=(record.left_id, record.right_id),
        metrics_failed=dict(computed.metrics_failed),
        isolate_report=report,
    )


def process_next(worker: str | None = None, metrics: list[str] | None = None) -> bool:
    """Claim and run one comparison. False when the queue is empty.

    The return value is what the loop paces on: a worker that finds nothing
    sleeps, and one that finds something asks again immediately.
    """
    who = worker or queue.worker_name()
    comparison_id = queue.claim_next(who)
    if comparison_id is None:
        return False

    started = time.perf_counter()
    print(f"--- {comparison_id} claimed by {who}", flush=True)
    try:
        with _heartbeat(comparison_id, who):
            built = run_comparison(comparison_id, metrics)
    except TreeRejected as exc:
        # Also a definite answer: the file itself has to change, or, for
        # polytomies, the uploader has to agree to resolving them.
        queue.finish(comparison_id, error=str(exc), polytomies=exc.polytomies)
        print(f"--- {comparison_id} failed: {exc}", flush=True)
        return True
    except NotComparable as exc:
        # A definite answer, not a fault: these two trees share no labels.
        # Failing with the reason beats retrying something that cannot succeed.
        queue.finish(comparison_id, error=f"Nothing to compare: {exc}")
        print(f"--- {comparison_id} failed: {exc}", flush=True)
        return True
    except Exception as exc:
        queue.finish(comparison_id, error=f"{type(exc).__name__}: {exc}")
        print(f"--- {comparison_id} failed: {exc}", flush=True)
        traceback.print_exc()
        return True

    # A comparison can be deleted while it is being computed — this takes
    # minutes on a large pair. Delete wins: the row is already gone, so
    # everything just written is unreachable and would otherwise sit on disk
    # with nothing referring to it.
    if db.comparison_by_id(comparison_id) is None:
        retention.remove_orphaned_stores(comparison_id, built.datasets)
        print(f"--- {comparison_id} was deleted while running; discarded", flush=True)
        return True

    queue.finish(
        comparison_id,
        metric_errors=built.metrics_failed,
        isolate_report=built.isolate_report,
    )
    for name, why in built.metrics_failed.items():
        # Said again at the end of the job, next to the "ready" line: the
        # per-metric failure was printed pages earlier, and a reader scanning for
        # the outcome of this comparison would not see it.
        print(f"--- {comparison_id} metric {name} produced nothing: {why}", flush=True)
    # A re-rooted comparison is ready: only now is its original marked
    # superseded, or deleted when the re-root was asked to replace it.
    # A failure before this point has left the original exactly as it was.
    try:
        settled = rerooting.settle_original(comparison_id)
    except Exception as exc:  # the new comparison is good; say what was not done
        settled = f"could not settle the original: {type(exc).__name__}: {exc}"
        traceback.print_exc()
    if settled:
        print(f"--- {comparison_id} re-root: {settled}", flush=True)
    # The raw bundle is most of a stored comparison and redundant once
    # ingested. Kept only when the job failed, where it is the evidence.
    freed = retention.discard_bundle(comparison_id)
    print(
        f"--- {comparison_id} ready in {time.perf_counter() - started:,.1f} s"
        + (f", {freed / 1024 / 1024:,.1f} MB of upload discarded" if freed else ""),
        flush=True,
    )
    return True


def work(
    once: bool = False,
    poll_seconds: float = 2.0,
    metrics: list[str] | None = None,
    lease_seconds: int = queue.DEFAULT_LEASE_SECONDS,
) -> int:
    """The worker loop.

    Polls rather than listens. At a handful of uploads a minute the latency
    that costs is bounded by `poll_seconds` and the query is an indexed lookup
    on a status column; LISTEN/NOTIFY would only work on PostgreSQL, and the
    queue must also run on SQLite.
    """
    who = queue.worker_name()
    print(f"worker {who} started; polling every {poll_seconds:g}s", flush=True)
    # Said at start, where an operator reads it, rather than discovered when
    # a large pair takes the machine down.
    try:
        budget = config.metric_memory()
    except ValueError as misconfigured:
        print(f"worker {who}: {misconfigured}; metrics with a memory estimate will not run", flush=True)
    else:
        print(
            f"worker {who}: memory budget for one metric "
            + (config.format_size(budget) if budget is not None
               else "not set (PHYLODELTA_METRIC_MEMORY), so MAST runs on any pair"),
            flush=True,
        )
    db.create_schema()

    while True:
        # Before claiming: a job whose worker died is unreachable until
        # someone returns it, and the worker that notices is whichever one is
        # next idle.
        requeued, failed = queue.reclaim_stale(lease_seconds)
        if requeued or failed:
            print(
                f"reclaimed {requeued} abandoned job(s), failed {failed} past retry",
                flush=True,
            )

        worked = process_next(who, metrics)
        if once and not worked:
            return 0
        if not worked:
            time.sleep(poll_seconds)
