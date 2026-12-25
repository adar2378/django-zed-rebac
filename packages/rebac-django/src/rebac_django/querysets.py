from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, ClassVar, Self, TypeVar

from django.db import models, transaction
from rebac_core import Actor, Evaluator, Fields, RebacError, Tier, current_context

from .compiler import compile_to_q, drop_required_guards, is_allow_all, is_allow_none
from .fields import record_fields
from .registry import registry

M = TypeVar("M", bound=models.Model)


@contextmanager
def consistent_read(*, using: str | None = None) -> Generator[None]:
    """Run tuple lookup and data query in one PostgreSQL REPEATABLE READ snapshot."""
    conn = transaction.get_connection(using)
    if conn.in_atomic_block:
        yield
        return
    with transaction.atomic(using=using):
        if conn.vendor == "postgresql":
            with conn.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if (ctx := current_context()) is not None:
            ctx.invalidate()
        yield


class RebacQuerySet(models.QuerySet[M]):
    """QuerySet with actor-scoped ReBAC filtering and bounded counts."""

    def for_actor(
        self,
        actor: Actor | None = None,
        *,
        permission: str = "read",
        evaluator: Evaluator | None = None,
    ) -> Self:
        """Return a queryset filtered to records the actor may access."""
        resource_type = registry.resource_type_for(self.model)
        if not resource_type:
            raise RebacError(f"Model {self.model.__qualname__} is not registered with ReBAC.")
        max_tier = registry.max_tier_for(self.model)
        ev = registry.get_evaluator() if evaluator is None else evaluator
        ir = drop_required_guards(
            ev.compile_filter(resource_type, permission, actor=actor, max_tier=max_tier), self.model
        )
        if is_allow_all(ir):
            return self
        if is_allow_none(ir):
            return self.none()
        return self.filter(compile_to_q(ir, model=self.model))

    def bounded_count(self, limit: int = 1001) -> int:
        """Return the row count capped at limit without sorting the full table."""
        return self.order_by().values_list("pk")[:limit].count()


class RebacManager(models.Manager[M]):
    """Manager whose default queryset is scoped to the active actor."""

    def get_queryset(self) -> RebacQuerySet[M]:
        """Return the default actor-scoped RebacQuerySet."""
        return self.unscoped().for_actor()

    def unscoped(self) -> RebacQuerySet[M]:
        """Return an unfiltered RebacQuerySet while preserving RelatedManager core_filters."""
        qs = RebacQuerySet[M](self.model, using=self._db)
        core_filters: dict[str, object] | None = getattr(self, "core_filters", None)
        return qs.filter(**core_filters) if core_filters else qs

    def for_actor(
        self,
        actor: Actor | None = None,
        *,
        permission: str = "read",
        evaluator: Evaluator | None = None,
    ) -> RebacQuerySet[M]:
        """Return a queryset explicitly scoped to actor and permission."""
        return self.unscoped().for_actor(actor, permission=permission, evaluator=evaluator)

    def bounded_count(self, limit: int = 1001) -> int:
        """Return the actor-scoped row count capped at limit."""
        return self.get_queryset().bounded_count(limit=limit)


class RebacMixin(models.Model):
    """Abstract model mixin declaring ReBAC resource metadata and access helpers."""

    rebac_resource_type: ClassVar[str] = ""
    rebac_max_tier: ClassVar[Tier | None] = None

    unscoped_objects: ClassVar[models.Manager[Any]] = models.Manager()

    class Meta:
        """Declare RebacMixin abstract with an unscoped base manager for Django internals."""

        abstract = True
        base_manager_name = "unscoped_objects"

    def _rebac_target(
        self,
        evaluator: Evaluator | None,
    ) -> tuple[Evaluator, str, str | None, Fields]:
        ev = registry.get_evaluator() if evaluator is None else evaluator
        resource_type = registry.resource_type_for(type(self))
        if not resource_type:
            raise RebacError(f"Model {type(self).__qualname__} is not registered with ReBAC.")
        resource_id = None if self.pk is None else str(self.pk)
        return ev, resource_type, resource_id, record_fields(self)

    def check_access(
        self,
        permission: str,
        *,
        actor: Actor | None = None,
        evaluator: Evaluator | None = None,
    ) -> bool:
        """Return whether the actor holds permission on this model instance."""
        ev, resource_type, resource_id, fields = self._rebac_target(evaluator)
        return ev.check(resource_type, permission, resource_id=resource_id, fields=fields, actor=actor)

    def require_access(
        self,
        permission: str,
        *,
        actor: Actor | None = None,
        evaluator: Evaluator | None = None,
    ) -> None:
        """Raise PermissionDenied if the actor lacks permission on this model instance."""
        ev, resource_type, resource_id, fields = self._rebac_target(evaluator)
        ev.require(resource_type, permission, resource_id=resource_id, fields=fields, actor=actor)

    def hidden_fields(
        self,
        *,
        actor: Actor | None = None,
        prefix: str = "read__",
        evaluator: Evaluator | None = None,
    ) -> frozenset[str]:
        """Return field names hidden from the actor by prefixed field-gated permissions."""
        ev, resource_type, resource_id, fields = self._rebac_target(evaluator)
        return ev.hidden_fields(
            resource_type,
            resource_id=resource_id,
            fields=fields,
            actor=actor,
            prefix=prefix,
        )
