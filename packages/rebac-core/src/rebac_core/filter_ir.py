from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import cast


@dataclass(frozen=True)
class AllowAll:
    """Allow every record unconditionally."""


@dataclass(frozen=True)
class AllowNone:
    """Deny every record unconditionally."""


Scalar = str | int | bool


@dataclass(frozen=True)
class InField:
    """Match records whose scope field value is in the allowed set."""

    field: str
    values: frozenset[Scalar]


@dataclass(frozen=True)
class DirectIds:
    """Match records whose primary identifier is in the allowed set."""

    values: frozenset[str]


@dataclass(frozen=True)
class GenericParent:
    """Match records linked via a polymorphic/generic parent of target_type."""

    field: str
    target_type: str
    target_ir: FilterIR


@dataclass(frozen=True)
class Lineage:
    """Match records that satisfy target_ir themselves or through an ancestor on their path."""

    path: str
    parent: str
    scope: tuple[str, ...]
    target_ir: FilterIR


@dataclass(frozen=True)
class And:
    """Conjunction of filter expressions."""

    items: tuple[FilterIR, ...]


@dataclass(frozen=True)
class Or:
    """Disjunction of filter expressions."""

    items: tuple[FilterIR, ...]


@dataclass(frozen=True)
class Not:
    """Negation of a filter expression (evaluates True when a missing/NULL field fails InField)."""

    item: FilterIR


FilterIR = AllowAll | AllowNone | InField | DirectIds | GenericParent | Lineage | And | Or | Not

Fields = Mapping[str, object] | Callable[[FilterIR], Mapping[str, object]]
"""Record facts, or a reader supplying exactly the facts one filter names; an absent key is unknown."""


def lineage_rows(fields: Mapping[str, object], path: str) -> Iterable[tuple[str | None, Fields]] | None:
    """Return the row and ancestors known for a lineage path, or None when unknown."""
    return cast(Iterable[tuple[str | None, Fields]] | None, fields.get(f"{path}.__lineage__"))


def read_fields(fields: Fields | None, ir: FilterIR) -> Mapping[str, object]:
    """Return the known facts that ir names."""
    if fields is None or isinstance(ir, (AllowAll, AllowNone)):
        return {}
    return fields(ir) if callable(fields) else fields


def _scalar_kind(values: frozenset[Scalar]) -> str | None:
    if not values:
        return "empty"
    kinds = {"bool" if isinstance(v, bool) else type(v).__name__ for v in values}
    return next(iter(kinds)) if len(kinds) == 1 else None


def _combine(items: tuple[FilterIR, ...], *, is_and: bool) -> FilterIR:
    group_cls = And if is_and else Or
    flat: list[FilterIR] = []
    stack = list(reversed(items))
    while stack:
        item = stack.pop()
        if isinstance(item, group_cls):
            stack.extend(reversed(item.items))
        else:
            flat.append(item)

    by_field: dict[tuple[str, str], frozenset[Scalar]] = {}
    direct: frozenset[str] | None = None
    others: list[FilterIR] = []
    seen: set[FilterIR] = set()

    for item in flat:
        match item:
            case AllowNone():
                if is_and:
                    return AllowNone()
            case AllowAll():
                if not is_and:
                    return AllowAll()
            case InField(field=field, values=values):
                kind = _scalar_kind(values)
                if kind == "empty":
                    if is_and:
                        return AllowNone()
                    continue
                if kind is None:
                    if item not in seen:
                        seen.add(item)
                        others.append(item)
                    continue
                key = (field, kind)
                if is_and:
                    merged = values if key not in by_field else by_field[key] & values
                    if not merged:
                        return AllowNone()
                    by_field[key] = merged
                else:
                    by_field[key] = values if key not in by_field else by_field[key] | values
            case DirectIds(values=values):
                if is_and:
                    direct = values if direct is None else direct & values
                    if not direct:
                        return AllowNone()
                elif values:
                    direct = values if direct is None else direct | values
            case _:
                if item not in seen:
                    seen.add(item)
                    others.append(item)

    if is_and:
        remaining: list[FilterIR] = []
        for other in others:
            match other:
                case Not(item=DirectIds(values=excl)) if direct is not None:
                    direct = direct - excl
                    if not direct:
                        return AllowNone()
                case Not(item=InField(field=field, values=excl)):
                    kind = _scalar_kind(excl)
                    key = (field, kind) if kind is not None else None
                    if key is not None and key in by_field:
                        by_field[key] = by_field[key] - excl
                        if not by_field[key]:
                            return AllowNone()
                    else:
                        remaining.append(other)
                case _:
                    remaining.append(other)
        others = remaining

    result: list[FilterIR] = []
    if direct is not None:
        result.append(DirectIds(direct))
    result.extend(InField(field, values) for (field, _), values in by_field.items())
    result.extend(others)

    if not result:
        return AllowAll() if is_and else AllowNone()
    if len(result) == 1:
        return result[0]
    return group_cls(tuple(result))


def combine_and(*items: FilterIR) -> FilterIR:
    """Return the simplified conjunction of filter expressions."""
    return _combine(items, is_and=True)


def combine_or(*items: FilterIR) -> FilterIR:
    """Return the simplified disjunction of filter expressions."""
    return _combine(items, is_and=False)


def negate(item: FilterIR) -> FilterIR:
    """Return the simplified negation of a filter expression."""
    match item:
        case AllowAll():
            return AllowNone()
        case AllowNone():
            return AllowAll()
        case Not(item=inner):
            return inner
        case InField(values=values) | DirectIds(values=values) if not values:
            return AllowAll()
        case _:
            return Not(item)


def _matches_scalar(value: object, allowed: frozenset[Scalar]) -> bool:
    if isinstance(value, bool):
        return any(isinstance(v, bool) and v is value for v in allowed)
    if isinstance(value, int):
        return any(
            (isinstance(v, int) and not isinstance(v, bool) and v == value)
            or (isinstance(v, str) and v == str(value))
            for v in allowed
        )
    if isinstance(value, str):
        return value in allowed
    return False


def _eval_ir(
    ir: FilterIR,
    resource_id: str | None,
    fields: Mapping[str, object],
    negated: bool,
) -> bool:
    match ir:
        case AllowAll():
            return True
        case AllowNone():
            return False
        case DirectIds(values=values):
            if resource_id is None:
                return negated
            return resource_id in values
        case InField(field=field, values=values):
            name = field.removesuffix("__isnull")
            if name not in fields:
                return negated
            value = fields[name]
            return _matches_scalar(value is None if name != field else value, values)
        case GenericParent(field=field, target_type=target_type, target_ir=target_ir):
            if f"{field}.__type__" not in fields:
                return negated
            if fields[f"{field}.__type__"] != target_type:
                return False
            parent_id = fields.get(field)
            prefix = f"{field}."
            parent_fields = {k.removeprefix(prefix): v for k, v in fields.items() if k.startswith(prefix)}
            return _eval_ir(
                target_ir,
                None if parent_id is None else str(parent_id),
                parent_fields,
                negated,
            )
        case Lineage(path=path, target_ir=target_ir):
            if (rows := lineage_rows(fields, path)) is None:
                return negated
            return any(
                _eval_ir(target_ir, row_id, read_fields(row, target_ir), negated)
                for row_id, row in rows
            )
        case And(items=items):
            return all(_eval_ir(item, resource_id, fields, negated) for item in items)
        case Or(items=items):
            return any(_eval_ir(item, resource_id, fields, negated) for item in items)
        case Not(item=inner):
            return not _eval_ir(inner, resource_id, fields, not negated)
        case _:
            raise TypeError(f"Unsupported FilterIR node: {ir!r}")


def evaluate_ir(
    ir: FilterIR,
    *,
    resource_id: str | None = None,
    fields: Fields | None = None,
    unknown: bool = False,
) -> bool:
    """Evaluate a compiled filter against a single record, resolving unknown facts to unknown."""
    return _eval_ir(ir, resource_id, read_fields(fields, ir), unknown)
