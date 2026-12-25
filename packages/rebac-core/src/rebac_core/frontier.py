from __future__ import annotations

from dataclasses import dataclass

from .filter_ir import AllowAll, AllowNone, DirectIds, FilterIR, InField, Scalar, combine_and, negate
from .schema import AttributeBinding


@dataclass(frozen=True)
class Frontier:
    """Co-finite set of object identifiers resolved from the relationship graph."""

    ids: frozenset[str] = frozenset()
    negated: bool = False

    @property
    def is_all(self) -> bool:
        """Return True when every identifier is matched."""
        return self.negated and not self.ids

    @property
    def is_empty(self) -> bool:
        """Return True when no identifier is matched."""
        return not self.negated and not self.ids

    def contains(self, value: str) -> bool:
        """Return True if value belongs to this frontier."""
        return (value not in self.ids) if self.negated else (value in self.ids)

    def union(self, other: Frontier) -> Frontier:
        """Return the set union of two frontiers."""
        if self.negated and other.negated:
            return Frontier(self.ids & other.ids, negated=True)
        if self.negated:
            return Frontier(self.ids - other.ids, negated=True)
        if other.negated:
            return Frontier(other.ids - self.ids, negated=True)
        return Frontier(self.ids | other.ids)

    def intersect(self, other: Frontier) -> Frontier:
        """Return the set intersection of two frontiers."""
        if self.negated and other.negated:
            return Frontier(self.ids | other.ids, negated=True)
        if self.negated:
            return Frontier(other.ids - self.ids)
        if other.negated:
            return Frontier(self.ids - other.ids)
        return Frontier(self.ids & other.ids)

    def subtract(self, other: Frontier) -> Frontier:
        """Return the set difference of two frontiers."""
        return self.intersect(Frontier(other.ids, negated=not other.negated))

    def to_direct_ir(self) -> FilterIR:
        """Convert this frontier into a DirectIds FilterIR."""
        if self.is_all:
            return AllowAll()
        if self.is_empty:
            return AllowNone()
        if self.negated:
            return negate(DirectIds(self.ids))
        return DirectIds(self.ids)


ALL = Frontier(frozenset(), negated=True)
EMPTY = Frontier(frozenset(), negated=False)


def row_filters_ir(filters: tuple[tuple[str, Scalar], ...]) -> FilterIR:
    """Compile a binding's row filters into a conjunction."""
    if not filters:
        return AllowAll()
    return combine_and(*(InField(k, frozenset({v})) for k, v in filters))


def attribute_ir(binding: AttributeBinding) -> FilterIR:
    """Compile the rows an attribute binding matches."""
    parts: list[FilterIR] = []
    if binding.value is not None:
        parts.append(InField(binding.field, frozenset({binding.value})))
    for key, val in binding.filters:
        parts.append(InField(key, frozenset({val})))
    return combine_and(*parts) if parts else AllowNone()
