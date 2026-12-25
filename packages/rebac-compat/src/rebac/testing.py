from __future__ import annotations

from collections.abc import Iterable

from django.db import models
from rebac_core import (
    Evaluator,
    RebacError,
    Schema,
    TupleStore,
    parse_zed,
)
from rebac_django import get_evaluator, model_resource_type, record_fields, registry

from .actors import to_actor
from .resources import to_object_ref


def check_permission(actor: object, permission: str, target: object) -> bool:
    """Return whether actor holds permission on target."""
    ev = get_evaluator()
    resolved_actor = to_actor(actor)
    if isinstance(target, models.Model):
        resource_type = model_resource_type(type(target))
        if resource_type is None:
            raise RebacError(f"Model {type(target).__qualname__} is not registered with ReBAC.")
        resource_id = None if target.pk is None else str(target.pk)
        return ev.check(
            resource_type,
            permission,
            resource_id=resource_id,
            fields=record_fields(target),
            actor=resolved_actor,
        )
    ref = to_object_ref(target)
    return ev.check(ref.object_type, permission, resource_id=ref.object_id, actor=resolved_actor)


def install_schema(schema: Schema | str, *, store: TupleStore | None = None) -> Evaluator:
    """Parse schema if needed, install a new active evaluator, and return it."""
    parsed = parse_zed(schema) if isinstance(schema, str) else schema
    from rebac_django.evaluator import model_evaluator

    ev = model_evaluator(parsed, store)
    registry.set_evaluator(ev)
    return ev


def assert_decisions(checks: Iterable[tuple[object, str, object, bool]] = ()) -> None:
    """Assert that every (actor, permission, target, expected) decision matches the evaluator."""
    for actor, permission, target, expected in checks:
        actual = check_permission(actor, permission, target)
        if actual != expected:
            raise AssertionError(
                f"Expected {actor!r} {permission!r} on {target!r} to be {expected}, got {actual}"
            )


__all__ = [
    "assert_decisions",
    "check_permission",
    "install_schema",
]
