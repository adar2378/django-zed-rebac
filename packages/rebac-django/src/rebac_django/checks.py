from __future__ import annotations

from collections.abc import Sequence

from django.apps import AppConfig
from django.core import checks
from django.db import models
from rebac_core import (
    AttributeBinding,
    Definition,
    Evaluator,
    FieldBinding,
    PermArrow,
    PermBinOp,
    PermExpr,
    PermNil,
    PermRef,
    RebacError,
    Tier,
    classify_tier,
)

from .registry import registry


def _active_evaluator() -> Evaluator | None:
    try:
        return registry.get_evaluator()
    except RebacError:
        return None


def _in_app_configs(
    model: type[models.Model],
    app_configs: Sequence[AppConfig] | None,
) -> bool:
    return app_configs is None or model._meta.app_config in app_configs


def _normalize_field(name: str) -> str:
    return name.lstrip("-").removesuffix("_id")


def _direct_scope_columns(
    defn: Definition,
    expr: PermExpr,
    visiting: frozenset[str] = frozenset(),
) -> list[str]:
    columns: list[str] = []
    match expr:
        case PermNil():
            pass
        case PermRef(name=name):
            if name in defn.permissions and name not in visiting:
                columns.extend(
                    _direct_scope_columns(defn, defn.permissions[name].expr, visiting | {name})
                )
            elif name in defn.relations:
                binding = defn.relations[name].binding
                if isinstance(binding, FieldBinding) and "." not in binding.path:
                    columns.append(binding.path)
                elif isinstance(binding, AttributeBinding) and "." not in binding.field:
                    columns.append(binding.field)
        case PermArrow(relation=rel_name):
            rel = defn.relations.get(rel_name)
            if rel is not None:
                if isinstance(rel.binding, FieldBinding) and "." not in rel.binding.path:
                    columns.append(rel.binding.path)
                elif isinstance(rel.binding, AttributeBinding) and "." not in rel.binding.field:
                    columns.append(rel.binding.field)
        case PermBinOp(left=left, right=right):
            columns.extend(_direct_scope_columns(defn, left, visiting))
            columns.extend(_direct_scope_columns(defn, right, visiting))
    return list(dict.fromkeys(columns))


def _has_composite_index(
    model: type[models.Model],
    scope_col: str,
    order_field: str,
) -> bool:
    target_scope = _normalize_field(scope_col)
    target_order = _normalize_field(order_field)
    candidates: list[Sequence[str]] = [idx.fields for idx in model._meta.indexes]
    candidates.extend(
        c.fields for c in model._meta.constraints if isinstance(c, models.UniqueConstraint) and c.fields
    )
    for fields in candidates:
        if len(fields) < 2:
            continue
        if _normalize_field(fields[0]) == target_scope and _normalize_field(fields[1]) == target_order:
            return True
    return False


def check_model_tiers(
    app_configs: Sequence[AppConfig] | None,
    **kwargs: object,
) -> list[checks.CheckMessage]:
    """Verify registered models exist in the schema and do not exceed their declared max_tier."""
    ev = _active_evaluator()
    if ev is None:
        return []
    messages: list[checks.CheckMessage] = []
    for resource_type, model in registry.registered_models().items():
        if not _in_app_configs(model, app_configs):
            continue
        defn = ev.schema.get_definition(resource_type)
        if defn is None:
            messages.append(
                checks.Error(
                    f"Registered resource type {resource_type!r} is missing from the ReBAC schema.",
                    obj=model,
                    id="rebac.E002",
                )
            )
            continue
        max_tier = registry.max_tier_for(model)
        if max_tier is None:
            continue
        for perm_name in defn.permissions:
            actual = classify_tier(ev.schema, resource_type, perm_name)
            if actual > max_tier:
                messages.append(
                    checks.Error(
                        f"{resource_type}.{perm_name} compiles to {actual.value}, "
                        f"exceeding max_tier {max_tier.value}.",
                        obj=model,
                        id="rebac.E001",
                    )
                )
    return messages


def check_composite_indexes(
    app_configs: Sequence[AppConfig] | None,
    **kwargs: object,
) -> list[checks.CheckMessage]:
    """Warn when Tier-1 ordered models lack a composite index on (scope, ordering)."""
    ev = _active_evaluator()
    if ev is None:
        return []
    messages: list[checks.CheckMessage] = []
    for resource_type, model in registry.registered_models().items():
        if not _in_app_configs(model, app_configs):
            continue
        if classify_tier(ev.schema, resource_type, "read") != Tier.TIER_1:
            continue
        ordering = model._meta.ordering
        if not ordering or not isinstance(ordering[0], str):
            continue
        order_field = ordering[0].lstrip("-")
        defn = ev.schema.get_definition(resource_type)
        if defn is None or "read" not in defn.permissions:
            continue
        for scope_col in _direct_scope_columns(defn, defn.permissions["read"].expr):
            if _normalize_field(scope_col) == _normalize_field(order_field):
                continue
            if not _has_composite_index(model, scope_col, order_field):
                messages.append(
                    checks.Warning(
                        f"Tier-1 model {model._meta.label} orders by '{order_field}' "
                        f"without a composite index on ({scope_col!r}, {order_field!r}).",
                        hint=f"Add models.Index(fields=[{scope_col!r}, {order_field!r}]) to Meta.indexes.",
                        obj=model,
                        id="rebac.W101",
                    )
                )
    return messages
