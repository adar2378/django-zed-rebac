from __future__ import annotations

import uuid
from typing import cast

from django.db import models
from django.db.models import Exists, ExpressionWrapper, F, OuterRef, Q
from django.db.models.functions import Cast
from rebac_core import (
    AllowAll,
    AllowNone,
    And,
    DirectIds,
    FilterIR,
    GenericParent,
    InField,
    Lineage,
    Not,
    Or,
    Scalar,
    combine_and,
    combine_or,
    negate,
)

from .registry import registry, resolve_field


def _none_q(pk_field: str) -> Q:
    return Q(**{f"{pk_field}__in": []})


def is_allow_all(ir: FilterIR) -> bool:
    """Return True if the filter allows all records unconditionally."""
    return isinstance(ir, AllowAll)


def is_allow_none(ir: FilterIR) -> bool:
    """Return True if the filter denies all records unconditionally."""
    return isinstance(ir, AllowNone)


def _always_set(model: type[models.Model], path: str) -> bool:
    """Return True if every step of a relation path is a required column."""
    steps = path.replace("__", ".").split(".")
    for end in range(1, len(steps) + 1):
        resolved = resolve_field(model, ".".join(steps[:end]))
        field = None if resolved is None else resolved.field
        if not isinstance(field, models.Field) or not field.concrete or field.null:
            return False
    return True


def drop_required_guards(ir: FilterIR, model: type[models.Model]) -> FilterIR:
    """Drop non-NULL guards on required columns; only stored rows, never snapshots, satisfy them."""
    match ir:
        case InField(field=field, values=values) if field.endswith("__isnull"):
            required = values == frozenset({False}) and _always_set(model, field.removesuffix("__isnull"))
            return AllowAll() if required else ir
        case And(items=items):
            return combine_and(*(drop_required_guards(item, model) for item in items))
        case Or(items=items):
            return combine_or(*(drop_required_guards(item, model) for item in items))
        case Not(item=inner):
            return negate(drop_required_guards(inner, model))
        case _:
            return ir


def _value_field(model: type[models.Model] | None, path: str) -> object | None:
    resolved = None if model is None else resolve_field(model, path)
    if resolved is None:
        return None
    return cast(object, getattr(resolved.field, "target_field", resolved.field))


def _coerce_values(values: frozenset[Scalar] | frozenset[str], field: object | None) -> tuple[object, ...]:
    if field is None:
        return tuple(values)
    if isinstance(field, models.BooleanField):
        return tuple(v for v in values if isinstance(v, bool))
    if isinstance(field, (models.IntegerField, models.AutoField)):
        out: list[int] = []
        for v in values:
            if isinstance(v, bool):
                continue
            if isinstance(v, int):
                out.append(v)
            else:
                try:
                    out.append(int(v))
                except ValueError:
                    continue
        return tuple(out)
    if isinstance(field, models.UUIDField):
        uuids: list[uuid.UUID] = []
        for v in values:
            if isinstance(v, str):
                try:
                    uuids.append(uuid.UUID(v))
                except ValueError:
                    continue
        return tuple(uuids)
    if isinstance(field, (models.CharField, models.TextField)):
        return tuple(v for v in values if isinstance(v, str))
    return tuple(values)


def _matching_rows(ir: FilterIR, model: type[models.Model]) -> models.QuerySet[models.Model]:
    return model._base_manager.filter(_compile(ir, model, "pk", False)).order_by()


def _generic_parent_q(ir: GenericParent, model: type[models.Model] | None) -> Q | None:
    target = registry.model_for(ir.target_type)
    resolved = None if model is None else resolve_field(model, ir.field)
    if target is None or resolved is None:
        return None
    if isinstance(ir.target_ir, AllowNone):
        return _none_q("pk")
    lookup = ir.field.replace(".", "__")
    if resolved.generic_key is None:
        if getattr(resolved.field, "related_model", None) is not target:
            return _none_q("pk")
        return Q(**{f"{lookup}__in": _matching_rows(ir.target_ir, target).values("pk")})
    from django.contrib.contenttypes.models import ContentType

    prefix = lookup.removesuffix(lookup.rpartition("__")[2])
    ct_field, id_field = (f"{prefix}{name}" for name in resolved.generic_key)
    q = Q(**{ct_field: ContentType.objects.get_for_model(target)})
    if isinstance(ir.target_ir, AllowAll):
        return q
    rows = _matching_rows(ir.target_ir, target).values("pk")
    key = resolved.model._meta.get_field(resolved.generic_key[1])
    if isinstance(key, (models.CharField, models.TextField)):
        rows = rows.values(_key=Cast("pk", models.TextField()))
    return q & Q(**{f"{id_field}__in": rows})


def _lineage_q(ir: Lineage, model: type[models.Model] | None, pk_field: str) -> Q | None:
    lookup = ir.path.replace(".", "__")
    resolved = None if model is None else resolve_field(model, lookup)
    if resolved is None:
        return None
    prefix, _, column = lookup.rpartition("__")
    matched = _matching_rows(ir.target_ir, resolved.model)
    outer = f"{prefix}__" if prefix else ""
    scope = {name: OuterRef(f"{outer}{name}") for name in ir.scope}
    ancestors = matched.exclude(**{column: ""}).filter(**scope)
    path = ExpressionWrapper(OuterRef(lookup), output_field=models.TextField())
    ancestors = ancestors.alias(_path=path).filter(_path__startswith=F(column))
    return Q(**{f"{prefix or pk_field}__in": matched.values("pk")}) | Q(Exists(ancestors))


def _compile(ir: FilterIR, model: type[models.Model] | None, pk_field: str, negated: bool) -> Q:
    match ir:
        case AllowAll():
            return _none_q(pk_field) if negated else Q()
        case AllowNone():
            return Q() if negated else _none_q(pk_field)
        case DirectIds(values=values):
            coerced = _coerce_values(values, _value_field(model, pk_field))
            if not coerced:
                return Q() if negated else _none_q(pk_field)
            q = Q(**{f"{pk_field}__in": coerced})
            return ~q if negated else q
        case InField(field=field, values=values):
            lookup = field.replace(".", "__")
            if lookup.endswith("__isnull"):
                bools = [v for v in values if isinstance(v, bool)]
                if not bools:
                    return Q() if negated else _none_q(pk_field)
                q = Q(**{lookup: bools[0]})
                return ~q if negated else q
            coerced = _coerce_values(values, _value_field(model, lookup))
            if not coerced:
                return Q() if negated else _none_q(pk_field)
            q = Q(**{f"{lookup}__in": coerced})
            if negated:
                return Q(**{f"{lookup}__isnull": True}) | ~q
            return q
        case GenericParent() | Lineage():
            matched = (
                _generic_parent_q(ir, model)
                if isinstance(ir, GenericParent)
                else _lineage_q(ir, model, pk_field)
            )
            if matched is None:
                return _none_q(pk_field)
            return ~matched if negated else matched
        case Not(item=inner):
            return _compile(inner, model, pk_field, not negated)
        case And(items=items):
            if not items:
                return _none_q(pk_field) if negated else Q()
            result = _compile(items[0], model, pk_field, negated)
            for item in items[1:]:
                if negated and not result:
                    return Q()
                part = _compile(item, model, pk_field, negated)
                if negated:
                    if not part:
                        return Q()
                    result = result | part
                else:
                    result = result & part
            return result
        case Or(items=items):
            if not items:
                return Q() if negated else _none_q(pk_field)
            result = _compile(items[0], model, pk_field, negated)
            for item in items[1:]:
                if not negated and not result:
                    return Q()
                part = _compile(item, model, pk_field, negated)
                if negated:
                    result = result & part
                else:
                    if not part:
                        return Q()
                    result = result | part
            return result
        case _:
            raise TypeError(f"Unsupported FilterIR node: {ir!r}")


def compile_to_q(
    ir: FilterIR,
    *,
    model: type[models.Model] | None = None,
    pk_field: str = "pk",
) -> Q:
    """Compile a FilterIR expression into a Django Q object with NULL and type parity."""
    return _compile(ir, model, pk_field, False)
