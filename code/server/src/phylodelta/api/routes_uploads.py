"""Accepting comparison bundles, and reporting on them.

A comparison arrives in **one request**: both trees and, where the
species differ, both typing tables. One request because a comparison is the
unit the user is asking for — uploading half of one leaves a state with no
meaning, and a multi-step upload would have to invent a session to hold the
halves together.

The request does not compute anything. Ingesting a 500k-node tree and building
its correspondence is seconds to minutes, which is not a thing to do
while a connection is held open and a proxy's read timeout runs. So the
endpoint does exactly three things — receive the bytes, check they are
plausible, record a `pending` row — and returns **202 Accepted**, which is the
status code that means precisely this: taken, not yet done.

What makes that safe is that `pending` datasets are not servable. `dataset_for`
returns only `ready` rows, so between the upload and the job there is no window
in which a half-built store can be read as though it were finished.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile, status

from .. import db, rerooting, retention, uploads
from ..db import jobs as queue
from . import errors
from .access import comparison_missing
from .identity import current_owner
from .routes_meta import API_PREFIX
from ..metrics import registry as metric_registry
from ..metrics import registry_pairs
from .schemas import (
    ComparisonRemoved,
    ComparisonStatusResponse,
    RerootAccepted,
    RerootRequest,
    UploadAccepted,
)

router = APIRouter(prefix=f"{API_PREFIX}/comparisons", tags=["comparisons"])


def _isoformat(value) -> str | None:
    return value.isoformat() if value is not None else None


#: What a bundle is computed with when the request does not say.
DEFAULT_UPLOAD_METRICS = ["rf"]


def _validated_metrics(raw: str | None) -> list[str]:
    """Parse the requested metric names, or refuse with the list that exists.

    A typo that silently fell back to the default would produce a comparison
    the user did not ask for and cannot tell apart from one they did.
    """
    wanted = [name.strip() for name in (raw or "").split(",") if name.strip()]
    if not wanted:
        return list(DEFAULT_UPLOAD_METRICS)

    known = metric_registry.discover()
    unknown = [name for name in wanted if name not in known]
    if unknown:
        raise errors.ApiError(
            422,
            "unknown_metric",
            f"No metric named {', '.join(repr(name) for name in unknown)}.",
            f"This server has: {', '.join(sorted(known))}.",
        )
    # Order preserved, duplicates dropped: asking for the same metric twice is
    # a slip, not a request to compute it twice.
    seen: dict[str, None] = {}
    for name in wanted:
        seen.setdefault(name, None)
    return list(seen)


@router.post(
    "",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload two trees and their isolate data as one comparison.",
    response_description="Accepted for processing; poll the status endpoint.",
)
def upload_comparison(
    owner: str = Depends(current_owner),
    left_tree: UploadFile = File(description="Newick tree, required."),
    right_tree: UploadFile = File(description="Newick tree, required."),
    left_isolates: UploadFile | None = File(
        default=None,
        description=(
            "Isolate data for the left tree, tab- or comma-separated (a tab in "
            "the first line means TSV). Optional: omit it when there is none. "
            "When both trees share one table, send it here once and set "
            "`isolates_shared`."
        ),
    ),
    right_isolates: UploadFile | None = File(
        default=None,
        description="Isolate data for the right tree, as left_isolates.",
    ),
    left_isolates_key: str | None = Form(
        default=None,
        description=(
            "The column of left_isolates whose values are the tree's leaf "
            "labels. Defaults to `ST`. A column the header does not have is "
            "refused at upload, with the columns it does have."
        ),
        examples=["ST"],
    ),
    right_isolates_key: str | None = Form(
        default=None, description="As left_isolates_key, for right_isolates."
    ),
    isolates_shared: bool = Form(
        default=False,
        description=(
            "left_isolates is the table for both trees. Without it, a "
            "left_isolates sent alone belongs to the left tree only."
        ),
    ),
    name: str | None = Form(
        default=None,
        description="What to call this comparison. Defaults to the two filenames.",
    ),
    left_species: str | None = Form(
        default=None,
        description=(
            "What organism the left tree is. Optional. Given for both trees, "
            "it is what lets the result say whether matching leaf labels mean "
            "the same organisms — sequence types are numbered per species, so "
            "across species an identical label is a coincidence. Left out, the "
            "result says species was not declared rather than assuming."
        ),
    ),
    right_species: str | None = Form(default=None, description="As left_species."),
    metrics: str | None = Form(
        default=None,
        description=(
            "Which comparison metrics to compute, comma-separated. Defaults to "
            "`rf`. GET /api/v1/metrics lists what this server has and which are "
            "available. Several cost little more than one: the reconciliation "
            "and the clade correspondence are done once per pair and every "
            "metric runs against them."
        ),
        examples=["rf", "rf,triplet"],
    ),
    resolve_polytomies: bool = Form(
        default=False,
        description=(
            "Resolve any polytomies with zero-length branches instead of "
            "refusing the tree. Left false, a tree with polytomies fails with "
            "`polytomies` in its status, and POST "
            "`/comparisons/{id}/resolve-polytomies` resolves them after the fact."
        ),
    ),
) -> UploadAccepted:
    """Receive a bundle and record it as pending.

    The metric choice is validated **first**, before any bytes are read: the
    names are in the request, so an unknown one is refused before streaming a
    hundred megabytes to disk.

    Defined with `def` rather than `async def` on purpose: reading an upload is
    blocking file I/O, and FastAPI runs a sync endpoint on a threadpool. In an
    `async def` the same reads would stall the event loop for every other
    request in the process.
    """
    chosen = _validated_metrics(metrics)

    sources = {
        role: (upload.filename or role, upload.file)
        for role, upload in (
            ("left_tree", left_tree),
            ("right_tree", right_tree),
            ("left_isolates", left_isolates),
            ("right_isolates", right_isolates),
        )
        if upload is not None and upload.filename
    }

    try:
        bundle = uploads.accept(
            sources,
            display_name=(name or "").strip(),
            left_species=(left_species or "").strip(),
            right_species=(right_species or "").strip(),
            isolate_keys={
                role: key
                for role, key in (
                    ("left_isolates", left_isolates_key),
                    ("right_isolates", right_isolates_key),
                )
                if key is not None
            },
            shared_isolates=isolates_shared,
        )
    except uploads.UploadRejected as rejected:
        raise errors.bad_request(
            "upload_rejected",
            str(rejected),
            (
                f"Check the {rejected.role_hint!r} part of the request."
                if rejected.role_hint
                else "Send left_tree and right_tree as multipart file parts."
            ),
        ) from None

    try:
        db.record_upload(
            comparison_id=bundle.comparison_id,
            left_id=bundle.left_id,
            right_id=bundle.right_id,
            owner_id=owner,
            display_name=bundle.display_name,
            left_source=bundle.files["left_tree"].original_name,
            right_source=bundle.files["right_tree"].original_name,
            store_path=f"pairs/{bundle.comparison_id}",
            metrics=",".join(chosen),
            resolve_polytomies=resolve_polytomies,
        )
    except Exception:
        # The bytes are on disk but nothing refers to them. Remove them rather
        # than leave an orphan that no owner can reach and no job will claim.
        uploads.discard(bundle.directory)
        raise

    return UploadAccepted(
        id=bundle.comparison_id,
        status="pending",
        left_id=bundle.left_id,
        right_id=bundle.right_id,
        poll=f"{API_PREFIX}/comparisons/{bundle.comparison_id}/status",
    )


def _metric_errors(record) -> dict[str, str]:
    """The row's recorded per-metric failures, or nothing.

    Guarded rather than trusted: the column is JSON written by the worker, and a
    status poll must not 500 because a row predates the column or holds something
    unexpected. A malformed value is reported as no failures.
    """
    raw = getattr(record, "metric_errors", None)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): str(v) for k, v in parsed.items()}


def _isolate_report(record) -> dict[str, dict]:
    """The row's per-side isolate join report, guarded as above."""
    raw = getattr(record, "isolate_report", None)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}


def _polytomies(record) -> dict[str, dict] | None:
    """The row's polytomy refusal, guarded as above."""
    raw = getattr(record, "polytomies", None)
    try:
        parsed = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return {str(k): v for k, v in parsed.items() if isinstance(v, dict)} or None


@router.get(
    "/{comparison_id}/status",
    response_model=ComparisonStatusResponse,
    summary="Whether an uploaded comparison is ready yet.",
)
def comparison_status(
    owner: str = Depends(current_owner),
    comparison_id: str = Path(description="The id returned by the upload."),
) -> ComparisonStatusResponse:
    """Poll here after uploading.

    Answers in every status, including `failed` — which is the point. A client
    that can only observe success has to distinguish "still working" from
    "never going to work" by waiting, and the honest answer is available here
    as soon as the job records it.
    """
    record = db.comparison_for(owner, comparison_id)
    if record is None:
        # Same 404 for "not yours" as for "no such id" — see api/access.py —
        # unless this owner replaced it by re-rooting.
        raise comparison_missing(owner, comparison_id, "GET /api/v1/datasets lists what you have.")
    requested = [m for m in (record.metrics or "").split(",") if m]
    # What the store actually holds, not what the row hoped for. A metric that
    # raised left nothing behind, and this is the same source the datasets
    # listing and the slicing routes answer from, so a client cannot be told a
    # metric is ready here and refused it there.
    ready_metrics = (
        registry_pairs.available(record.id)
        if record.status is db.ComparisonStatus.READY
        else []
    )
    return ComparisonStatusResponse(
        id=record.id,
        status=record.status.value,
        display_name=record.display_name or record.id,
        metrics=requested,
        metrics_ready=ready_metrics,
        metrics_failed=_metric_errors(record),
        isolates=_isolate_report(record),
        created_at=_isoformat(record.created_at) or "",
        finished_at=_isoformat(record.finished_at),
        error=record.error,
        polytomies=_polytomies(record),
        ready=record.status is db.ComparisonStatus.READY,
        rerooted_from=record.rerooted_from,
        reroot=json.loads(record.reroot) if record.reroot else None,
        superseded_by=record.superseded_by,
    )


@router.post(
    "/{comparison_id}/resolve-polytomies",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Build a comparison refused for polytomies, resolving them.",
    response_description="Queued again; poll the status endpoint.",
)
def resolve_polytomies(
    owner: str = Depends(current_owner),
    comparison_id: str = Path(description="A comparison that failed with `polytomies`."),
) -> UploadAccepted:
    """The uploader's agreement to have polytomies resolved.

    The same comparison is queued again from the upload it kept, so nothing is
    sent twice. Each polytomy is resolved by pairing its children in file order
    under zero-length branches; the added nodes are marked, and differences
    inside them mean nothing.
    """
    record = db.comparison_for(owner, comparison_id)
    if record is None:
        raise comparison_missing(owner, comparison_id, "GET /api/v1/datasets lists what you have.")
    if not queue.request_resolution(owner, comparison_id):
        raise errors.ApiError(
            409,
            "nothing_to_resolve",
            "This comparison was not refused for polytomies.",
            "Only a failed comparison whose status lists `polytomies` can be resolved.",
        )
    return UploadAccepted(
        id=record.id,
        status="pending",
        left_id=record.left_id,
        right_id=record.right_id,
        poll=f"{API_PREFIX}/comparisons/{record.id}/status",
    )


@router.post(
    "/{comparison_id}/reroot",
    response_model=RerootAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-root one tree, as a new comparison built like an upload.",
    response_description="Accepted for building; poll the status endpoint.",
)
def reroot_comparison(
    body: RerootRequest,
    owner: str = Depends(current_owner),
    comparison_id: str = Path(description="The comparison whose tree to re-root."),
) -> RerootAccepted:
    """Re-root the left or right tree and compute the comparison again.

    Every metric here is rooted, so the result is a new comparison with new
    ids, built by the worker from the two trees written out as Newick, with the
    original's metrics. Its typing data is the original's, copied by leaf
    label. The original is untouched until the new one is ready; then it is
    marked `superseded_by`, or deleted when `replace` is set.
    """
    try:
        bundle, info = rerooting.request(
            owner, comparison_id, body.side, node=body.node, replace=body.replace,
        )
    except LookupError:
        raise comparison_missing(owner, comparison_id, "GET /api/v1/datasets lists what you have.") from None
    except (rerooting.RerootNotPossible, rerooting.RerootRefused) as refused:
        raise errors.bad_request(
            "reroot_refused",
            str(refused),
            "Re-root above a node below the root's children.",
        ) from None
    return RerootAccepted(
        id=bundle.comparison_id,
        status="pending",
        rerooted_from=comparison_id,
        poll=f"{API_PREFIX}/comparisons/{bundle.comparison_id}/status",
        reroot=info,
    )


@router.delete(
    "/{comparison_id}",
    response_model=ComparisonRemoved,
    summary="Delete a comparison and the data only it was using.",
)
def delete_comparison(
    owner: str = Depends(current_owner),
    comparison_id: str = Path(description="The comparison to remove."),
    metric: str | None = Query(
        None,
        description=(
            "Remove only this metric's comparison of the pair (§8.7). The pair, "
            "its trees and its other metrics stay; if it has no other, the whole "
            "comparison goes, as without this."
        ),
    ),
) -> ComparisonRemoved:
    """Remove a comparison, its trees and its typing data.

    **This is the only way data leaves.** There is no expiry clock and no
    quota: a comparison lives until someone deletes it. A sweep that
    removed results on a timer would risk taking one out from under work in
    progress, which on a single research VM is the worse failure.

    Removes the derived stores as well as the rows — removing the row alone
    would leave the expensive half on disk, which is the problem this solves.
    Trees still referenced by another comparison are kept.

    Deleting a comparison that is **currently being computed** is allowed. The
    worker notices its row has gone and discards what it built, rather than
    finishing into a comparison nobody can reach.
    """
    removed = None
    if metric:
        record = db.comparison_for(owner, comparison_id)
        others = []
        if record is not None:
            asked = {m for m in (record.metrics or "").split(",") if m}
            known = asked | set(registry_pairs.available(comparison_id)) | set(_metric_errors(record))
            if metric not in known:
                # Refused by name: removing nothing and reporting success would
                # read as "deleted" for a comparison that never existed.
                raise errors.not_found(
                    "metric_not_computed",
                    f"Comparison {comparison_id!r} has no metric {metric!r}.",
                    f"It has: {', '.join(sorted(known)) or 'none'}.",
                )
            others = sorted(known - {metric})
        if others:
            removed = retention.remove_metric(owner, comparison_id, metric)
            registry_pairs.reset_cache()
    if removed is None:
        removed = retention.remove_comparison(owner, comparison_id)
    if removed is None:
        # The same 404 a stranger gets, so deletion cannot probe for existence.
        raise errors.not_found(
            "comparison_not_found",
            f"No comparison {comparison_id!r}.",
            "GET /api/v1/datasets lists what you have.",
        )
    return ComparisonRemoved(
        id=removed.comparison_id,
        datasets_removed=removed.datasets,
        bytes_freed=removed.bytes_freed,
    )
