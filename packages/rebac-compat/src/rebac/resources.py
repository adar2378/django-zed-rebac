from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.db import models, router
from rebac_core import ObjectRef
from rebac_django import model_for_resource_type, model_resource_type

from .actors import user_subject_type

if TYPE_CHECKING:
    from django.contrib.contenttypes.models import ContentType


@dataclass(frozen=True)
class GenericTarget:
    """What a generic foreign key stores for a row: its canonical model and primary key."""

    model: type[models.Model]
    object_id: object
    using: str

    @property
    def object_type(self) -> str:
        """Return the resource type of the canonical model."""
        return model_resource_type(self.model) or ""

    @property
    def ref(self) -> ObjectRef:
        """Return the object reference of the canonical row."""
        return ObjectRef.of(self.object_type, self.object_id)

    @property
    def content_type(self) -> ContentType:
        """Return the content type of the canonical model."""
        from django.contrib.contenttypes.models import ContentType

        return ContentType.objects.db_manager(self.using).get_for_model(self.model)

    def lookups(self, model: type[models.Model], name: str) -> dict[str, object]:
        """Return filter keywords for rows of model whose generic foreign key name holds this target."""
        from django.contrib.contenttypes.fields import GenericForeignKey

        field: object = model._meta.get_field(name)
        if not isinstance(field, GenericForeignKey):
            raise ValueError(f"{model.__name__}.{name} is not a GenericForeignKey")
        return {field.ct_field: self.content_type, field.fk_field: self.object_id}


def canonical_model(model: type[models.Model]) -> type[models.Model] | None:
    """Return the topmost registered model sharing model's primary key, or None."""
    current = model._meta.concrete_model or model
    found = current if model_resource_type(current) else None
    while isinstance(pk := current._meta.pk, models.OneToOneField) and pk.remote_field.parent_link:
        current = pk.related_model
        if model_resource_type(current):
            found = current
    return found


def model_for_subject_type(subject_type: str) -> tuple[type[models.Model], str] | None:
    """Resolve a subject type to a (model, lookup_field) pair, or None."""
    model = model_for_resource_type(subject_type)
    if model is not None:
        return (model, "pk")
    if subject_type == user_subject_type():
        return (get_user_model(), "pk")
    return None


def stores_rows(model: type[models.Model]) -> bool:
    """Return True if the Django model stores its own database rows."""
    return not model._meta.abstract and not model._meta.proxy


def to_object_ref(obj: object) -> ObjectRef:
    """Convert an ObjectRef, string, or Django model instance into an ObjectRef."""
    if isinstance(obj, ObjectRef):
        return obj
    if isinstance(obj, str):
        return ObjectRef.parse(obj)
    if isinstance(obj, models.Model):
        resource_type = model_resource_type(type(obj))
        if resource_type is None:
            raise ValueError(f"Model {type(obj).__name__!r} is not registered as a ReBAC resource")
        pk: object = obj.pk
        if pk is None:
            raise ValueError(f"Cannot build ObjectRef for unsaved {type(obj).__name__!r} instance")
        return ObjectRef.of(resource_type, pk)
    raise TypeError(f"Expected ObjectRef, str, or Django model, got {type(obj).__name__}")


def generic_target(obj: models.Model, *, using: str | None = None) -> GenericTarget:
    """Return what a generic foreign key stores for obj, naming its canonical model."""
    model = canonical_model(type(obj))
    if model is None:
        raise ValueError(f"{type(obj).__name__} has no resource type: a generic foreign key cannot name it")
    pk: object = obj.pk
    if pk is None:
        raise ValueError(f"An unsaved {type(obj).__name__} has no primary key to name")
    return GenericTarget(model, pk, using or obj._state.db or router.db_for_read(model))


__all__ = [
    "GenericTarget",
    "canonical_model",
    "generic_target",
    "model_for_resource_type",
    "model_for_subject_type",
    "model_resource_type",
    "stores_rows",
    "to_object_ref",
]
