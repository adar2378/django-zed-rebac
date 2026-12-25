from __future__ import annotations

from collections.abc import Mapping

from django.db import models
from rebac_core import Actor, ObjectRef, RebacError, SubjectRef, field_gated_actions
from rebac_django import get_evaluator, model_resource_type, record_fields


def _require_resource_type(model: type[models.Model]) -> str:
    resource_type = model_resource_type(model)
    if resource_type is None:
        raise RebacError(f"Model {model.__qualname__} is not registered with ReBAC.")
    return resource_type


def redacted_fields(
    instance: models.Model,
    *,
    actor: Actor | None = None,
    prefix: str = "read__",
) -> frozenset[str]:
    """Return field names hidden from actor on instance."""
    ev = get_evaluator()
    resource_type = _require_resource_type(type(instance))
    resource_id = None if instance.pk is None else str(instance.pk)
    return ev.hidden_fields(
        resource_type,
        resource_id=resource_id,
        fields=record_fields(instance),
        actor=actor,
        prefix=prefix,
    )


def gated_read_fields(
    model: type[models.Model],
    *,
    prefix: str = "read__",
) -> frozenset[str]:
    """Return field names gated by prefixed read permissions on model."""
    resource_type = _require_resource_type(model)
    return frozenset(field_gated_actions(get_evaluator().schema, resource_type, prefix=prefix).keys())


def check_field_access(
    *,
    subject: SubjectRef,
    action: str,
    resource: ObjectRef,
    fields: Mapping[str, object] | None = None,
) -> bool:
    """Return whether subject is permitted to perform action on resource."""
    return get_evaluator().check(
        resource.object_type,
        action,
        resource_id=resource.object_id,
        fields=fields,
        actor=subject,
    )


__all__ = [
    "check_field_access",
    "gated_read_fields",
    "redacted_fields",
]
