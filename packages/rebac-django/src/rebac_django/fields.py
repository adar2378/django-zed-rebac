from __future__ import annotations

import uuid
from collections.abc import Mapping
from functools import partial
from itertools import accumulate
from typing import cast

from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist
from django.db import models
from rebac_core import And, Fields, FilterIR, GenericParent, InField, Lineage, Not, Or

from .registry import registry, resolve_field

_UNKNOWN = object()


def _related(instance: models.Model, name: str) -> object:
    """Return the row one to-one step away, None when absent, or _UNKNOWN for any other name."""
    try:
        field = instance._meta.get_field(name)
    except FieldDoesNotExist:
        return _UNKNOWN
    if isinstance(field, models.OneToOneRel):
        name = field.get_accessor_name() or name
    elif not isinstance(field, models.ForeignKey):
        return _UNKNOWN
    else:
        name = field.name
    try:
        return cast(object, getattr(instance, name))
    except ObjectDoesNotExist:
        return None


def _owner(instance: models.Model, path: str) -> tuple[object, str]:
    """Return the row holding the last step of path, and that step's name."""
    *steps, name = path.replace("__", ".").split(".")
    current: object = instance
    for step in steps:
        if not isinstance(current, models.Model):
            break
        current = _related(current, step)
    return current, name


def _read_path(instance: models.Model, path: str) -> object:
    owner, name = _owner(instance, path)
    if not isinstance(owner, models.Model):
        return owner
    if name == "pk":
        value: object = owner.pk
    else:
        try:
            field = owner._meta.get_field(name)
        except FieldDoesNotExist:
            return _UNKNOWN
        if isinstance(field, models.Field) and field.concrete and not field.many_to_many:
            value = cast(object, field.value_from_object(owner))
        else:
            value = _related(owner, name)
    if isinstance(value, models.Model):
        value = value.pk
    return str(value) if isinstance(value, uuid.UUID) else value


def _parent_fields(instance: models.Model, ir: GenericParent) -> Mapping[str, object]:
    owner, name = _owner(instance, ir.field)
    if owner is None:
        return {ir.field: None, f"{ir.field}.__type__": None}
    if not isinstance(owner, models.Model):
        return {}
    resolved = resolve_field(type(owner), name)
    if resolved is None:
        return {}
    parent = cast(object, getattr(owner, name)) if resolved.generic_key else _related(owner, name)
    if parent is not None and not isinstance(parent, models.Model):
        return {}
    parent_type = None if parent is None else registry.resource_type_for(type(parent))
    fields: dict[str, object] = {
        ir.field: None if parent is None else parent.pk,
        f"{ir.field}.__type__": parent_type,
    }
    if parent is not None and parent_type == ir.target_type:
        nested = extract_record_fields(parent, ir.target_ir)
        fields.update({f"{ir.field}.{name}": value for name, value in nested.items()})
    return fields


def _lineage_fields(instance: models.Model, ir: Lineage) -> Mapping[str, object]:
    owner, column = _owner(instance, ir.path)
    if owner is _UNKNOWN:
        return {}
    rows: list[models.Model] = []
    if isinstance(owner, models.Model):
        rows.append(owner)
        # The parent's path places a new or moved row before its own path is maintained.
        parent = _related(owner, ir.parent)
        if parent is _UNKNOWN:
            return {}
        if isinstance(parent, models.Model):
            segments = [f"{part}/" for part in str(getattr(parent, column)).strip("/").split("/") if part]
            scope = {name: _read_path(owner, name) for name in ir.scope}
            rows += type(owner)._base_manager.using(owner._state.db).filter(
                **{f"{column}__in": list(accumulate(segments, initial="/"))[1:], **scope}
            )
    return {
        f"{ir.path}.__lineage__": tuple(
            (None if row.pk is None else str(row.pk), partial(extract_record_fields, row)) for row in rows
        )
    }


def extract_record_fields(instance: models.Model, ir: FilterIR) -> dict[str, object]:
    """Read exactly the facts ir names from a model instance, omitting any it cannot establish."""
    match ir:
        case InField(field=field):
            path = field.removesuffix("__isnull")
            value = _read_path(instance, path)
            return {} if value is _UNKNOWN else {path: value}
        case GenericParent():
            return dict(_parent_fields(instance, ir))
        case Lineage():
            return dict(_lineage_fields(instance, ir))
        case And(items=items) | Or(items=items):
            fields: dict[str, object] = {}
            for item in items:
                fields.update(extract_record_fields(instance, item))
            return fields
        case Not(item=item):
            return extract_record_fields(instance, item)
        case _:
            return {}


def record_fields(instance: models.Model) -> Fields:
    """Return a reader of the facts a filter names on instance."""
    return partial(extract_record_fields, instance)
