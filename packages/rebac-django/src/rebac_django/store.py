from __future__ import annotations

import threading
from collections.abc import Iterable

from django.db import transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models import QuerySet
from rebac_core import (
    ObjectRef,
    RelationshipFilter,
    RelationshipTuple,
    SubjectRef,
    current_context,
)

from .models import Relationship


def _filter_kwargs(filter: RelationshipFilter) -> dict[str, object] | None:
    if filter.subject_ids is not None and not filter.subject_ids:
        return None
    pairs: tuple[tuple[str, object], ...] = (
        ("object_type", filter.object_type),
        ("object_id", filter.object_id),
        ("relation", filter.relation),
        ("subject_type", filter.subject_type),
        ("subject_id", filter.subject_id),
        ("subject_id__in", filter.subject_ids),
        ("subject_relation", filter.subject_relation),
    )
    return {k: v for k, v in pairs if v is not None}


class DjangoTupleStore:
    """Django ORM-backed implementation of TupleStore."""

    def __init__(self, using: str | None = None) -> None:
        """Initialize the store with an optional database alias."""
        self._using = using
        self._lock = threading.Lock()
        self._generation = 0
        self._local = threading.local()

    def _queryset(self) -> QuerySet[Relationship]:
        qs = Relationship.objects.all()
        return qs.using(self._using) if self._using is not None else qs

    def _bump(self) -> None:
        with self._lock:
            self._generation += 1
        if (ctx := current_context()) is not None:
            ctx.invalidate()

    def _uncommitted(self) -> list[str | None]:
        pending: list[str | None] | None = getattr(self._local, "uncommitted", None)
        if pending is None:
            pending = []
            self._local.uncommitted = pending
        return pending

    def _reconcile_rollbacks(self) -> None:
        pending = self._uncommitted()
        if not pending:
            return
        conn: BaseDatabaseWrapper = transaction.get_connection(self._using)
        if not conn.in_atomic_block:
            pending.clear()
            self._bump()
            return
        active_sp = set(conn.savepoint_ids)
        remaining = [sp for sp in pending if sp is None or sp in active_sp]
        if len(remaining) != len(pending):
            pending[:] = remaining
            self._bump()

    def _record_mutation(self) -> None:
        self._bump()
        conn: BaseDatabaseWrapper = transaction.get_connection(self._using)
        if conn.in_atomic_block:
            pending = self._uncommitted()
            sp_id = conn.savepoint_ids[-1] if conn.savepoint_ids else None
            pending.append(sp_id)

            def _on_commit() -> None:
                pending.clear()
                self._bump()

            transaction.on_commit(_on_commit, using=self._using)

    @property
    def generation(self) -> int:
        """Return the current mutation generation, invalidating on rolled-back writes."""
        self._reconcile_rollbacks()
        with self._lock:
            return self._generation

    def read(self, filter: RelationshipFilter) -> tuple[RelationshipTuple, ...]:
        """Return all stored tuples matching the filter."""
        kwargs = _filter_kwargs(filter)
        if kwargs is None:
            return ()
        rows = (
            self._queryset()
            .filter(**kwargs)
            .values_list(
                "object_type",
                "object_id",
                "relation",
                "subject_type",
                "subject_id",
                "subject_relation",
            )
        )
        return tuple(
            RelationshipTuple(
                resource=ObjectRef(obj_type, obj_id),
                relation=relation,
                subject=SubjectRef(sub_type, sub_id, sub_rel),
            )
            for obj_type, obj_id, relation, sub_type, sub_id, sub_rel in rows
        )

    def write(self, tuples: Iterable[RelationshipTuple]) -> int:
        """Bulk-insert tuples ignoring conflicts and return the number processed."""
        rows = [
            Relationship(
                object_type=t.resource.object_type,
                object_id=t.resource.object_id,
                relation=t.relation,
                subject_type=t.subject.subject_type,
                subject_id=t.subject.subject_id,
                subject_relation=t.subject.optional_relation,
            )
            for t in tuples
        ]
        if not rows:
            return 0
        created = self._queryset().bulk_create(rows, ignore_conflicts=True)
        self._record_mutation()
        return len(created)

    def delete(self, filter: RelationshipFilter) -> int:
        """Delete all stored tuples matching the filter and return the count."""
        kwargs = _filter_kwargs(filter)
        if kwargs is None:
            return 0
        deleted, _ = self._queryset().filter(**kwargs).delete()
        if deleted > 0:
            self._record_mutation()
        return deleted
