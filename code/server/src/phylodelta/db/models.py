"""The relational half of the store.

What lives here and what does not
---------------------------------
Only what is **mutable, relational and concurrently written**: who owns which
dataset, when it arrived, what state it is in. The bulk — node columns,
correspondence, isolate tuples — stays in flat memory-mapped files, because the
access pattern there is a contiguous index range and that is a memcpy, not a
query.

**Metadata is not duplicated here.** Leaf counts, depth, species and method stay
in each store's ``meta.json``, which remains authoritative and self-describing:
a store directory can be read without the database. This table holds ownership
and a pointer, and nothing a store already knows about itself.

**Owner is a column, never a path segment.** `store_path` does not contain the
owner id, so sharing can be added as a new table rather than a data migration.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


class DatasetKind(str, enum.Enum):
    TREE = "tree"
    ISOLATES = "isolates"


class DatasetStatus(str, enum.Enum):
    #: Uploaded and accepted, not yet ingested into a store.
    PENDING = "pending"
    #: Being parsed and written.
    INGESTING = "ingesting"
    #: A store exists and can be served.
    READY = "ready"
    #: Ingestion failed; `error` says why.
    FAILED = "failed"


class Dataset(Base):
    """A tree or an isolate table belonging to someone."""

    __tablename__ = "datasets"

    #: Opaque and unique. Not derived from the filename: two users uploading
    #: `vibrio-upgma-tree.nwk` must not collide, and a name is not an identity.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)

    #: Opaque subject id. Whether it comes from a PhyloViz token or a local
    #: account is decided behind `api.identity` and is not this table's concern,
    #: which is why there is no users table and no foreign key here.
    owner_id: Mapped[str] = mapped_column(String(128), index=True)

    kind: Mapped[DatasetKind] = mapped_column(Enum(DatasetKind))
    status: Mapped[DatasetStatus] = mapped_column(
        Enum(DatasetStatus), default=DatasetStatus.PENDING
    )

    #: What the user calls it. Not unique, not an identifier.
    display_name: Mapped[str] = mapped_column(String(255))
    #: The filename it arrived as, kept for provenance.
    source_name: Mapped[str] = mapped_column(String(255), default="")

    #: Where the store lives, relative to STORE_DIR. Owner-independent by
    #: design — see the module docstring.
    store_path: Mapped[str] = mapped_column(String(512), default="")

    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    comparisons_left: Mapped[list["Comparison"]] = relationship(
        back_populates="left", foreign_keys="Comparison.left_id"
    )

    __table_args__ = (
        # The query every read path makes: this owner's datasets of this kind.
        Index("ix_datasets_owner_kind", "owner_id", "kind"),
    )


class ComparisonStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    READY = "ready"
    FAILED = "failed"


class Comparison(Base):
    """A computed comparison between two of an owner's trees.

    Given a status because computing one is seconds to minutes and cannot
    happen inside a request. The row exists from the moment it is asked
    for, so a client has something to poll.
    """

    __tablename__ = "comparisons"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(128), index=True)

    #: What the user calls this comparison. Held here rather than read from
    #: either dataset: the user names the comparison, and reaching through a
    #: relationship to answer a status poll would be a second query — and a
    #: lazy load on a detached row.
    display_name: Mapped[str] = mapped_column(String(255), default="")

    left_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"))
    right_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"))

    status: Mapped[ComparisonStatus] = mapped_column(
        Enum(ComparisonStatus), default=ComparisonStatus.PENDING
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: Which metrics to compute, comma-separated, chosen at upload.
    #:
    #: On the row rather than as a worker flag, so each comparison gets what it
    #: was uploaded with, and a retry reaches the same answer.
    metrics: Mapped[str] = mapped_column(String(255), default="rf")

    #: Metrics that were asked for and did not produce anything, as JSON
    #: ``{name: reason}``. Null when every requested metric succeeded.
    #:
    #: A metric failing is **not** a failed comparison: the row goes `ready`
    #: with `error` null, so this is where the API learns which metric is
    #: missing and why.
    #:
    #: JSON in a text column rather than a table: there are one or two per
    #: comparison and nothing queries across them.
    metric_errors: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: How each uploaded isolate table met its tree, as JSON
    #: ``{"left": {...}, "right": {...}}`` -- ``JoinReport.as_json``.
    #: Null with no table. Beside ``metric_errors`` for the same reason: a
    #: table that matched nothing does not fail the comparison, so this is
    #: where saying so goes.
    isolate_report: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: Resolve polytomies at ingest rather than refuse them. Asked for at
    #: upload, or by the uploader after a refusal (``request_resolution``).
    resolve_polytomies: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Why a comparison was refused for polytomies, as JSON
    #: ``{"left": {"count", "largest", "added"}, ...}`` with only the sides
    #: that have them; what lets a client offer to resolve them. Null otherwise.
    polytomies: Mapped[str | None] = mapped_column(Text, nullable=True)

    store_path: Mapped[str] = mapped_column(String(512), default="")

    # --- re-rooting ---------------------------------------------------------
    #: The comparison this one re-roots, when it was made by a re-root. Not a
    #: foreign key: the original may be deleted (``replace``), and this row must
    #: still say where it came from.
    rerooted_from: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    #: What the re-root was, as JSON: ``side``, ``node`` (a stored id of the
    #: original's tree), ``label``, ``mode``, ``replace``, and ``before`` — the
    #: original's summary per metric, so the header can show the number before
    #: and after even once the original is gone.
    reroot: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Set on a kept original once its re-rooted comparison is ready: the list
    #: marks it, and an old link to it says where the new one is.
    superseded_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # --- job state -------------------------------------------------------
    # A comparison is also the queue entry for computing it: there is exactly
    # one job per comparison with the same lifetime, so no separate jobs table.

    #: How many times a worker has claimed this. Bounded, so a job that
    #: crashes the worker every time fails honestly instead of cycling.
    attempts: Mapped[int] = mapped_column(Integer, default=0)

    #: Which worker holds it. Diagnostic — the claim is decided by the atomic
    #: UPDATE, not by this column.
    worker: Mapped[str | None] = mapped_column(String(128), nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: Refreshed while the job runs. A `running` row whose heartbeat has gone
    #: stale is one whose worker died: without this, a crash mid-job would
    #: leave the comparison `running` forever and unreachable by any worker.
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    left: Mapped[Dataset] = relationship(
        foreign_keys=[left_id], back_populates="comparisons_left"
    )
    right: Mapped[Dataset] = relationship(foreign_keys=[right_id])

    __table_args__ = (
        Index("ix_comparisons_owner", "owner_id", "status"),
        # The worker's own query: the oldest pending job, and stale running
        # ones to reclaim.
        Index("ix_comparisons_queue", "status", "created_at"),
        Index("ix_comparisons_pair", "left_id", "right_id"),
    )


class RerootedAway(Base):
    """A comparison deleted by a re-root with ``replace``, and what replaced it.

    The one deletion that leaves something behind. An old link to a comparison
    the user replaced by re-rooting should say where its replacement is, not
    404 — the user did not lose it, they moved it. Every other deletion leaves
    nothing, and every other requester gets the same 404 as for an id that
    never existed: this row is read only for its owner.

    Removed when the replacement is deleted, since then there is nothing left
    to point at; repointed when the replacement is itself replaced.
    """

    __tablename__ = "rerooted_away"

    old_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    new_id: Mapped[str] = mapped_column(String(64), index=True)
    owner_id: Mapped[str] = mapped_column(String(128), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
