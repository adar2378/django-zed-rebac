from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol

from .types import RelationshipFilter, RelationshipTuple


class TupleStore(Protocol):
    """Storage protocol for reading, writing, and deleting relationship tuples."""

    @property
    def generation(self) -> int:
        """Return a monotonic counter incremented on every store mutation."""
        ...

    def read(self, filter: RelationshipFilter) -> Sequence[RelationshipTuple]:
        """Return all tuples matching the filter."""
        ...

    def write(self, tuples: Iterable[RelationshipTuple]) -> int:
        """Insert tuples and return the number of newly added tuples."""
        ...

    def delete(self, filter: RelationshipFilter) -> int:
        """Delete all tuples matching the filter and return the number removed."""
        ...


class MemoryTupleStore:
    """In-memory set-backed implementation of TupleStore."""

    def __init__(self, tuples: Iterable[RelationshipTuple] = ()) -> None:
        """Initialize the store with optional starting tuples."""
        self._tuples: set[RelationshipTuple] = set(tuples)
        self._generation = 0

    @property
    def generation(self) -> int:
        """Return the current mutation generation."""
        return self._generation

    def read(self, filter: RelationshipFilter) -> Sequence[RelationshipTuple]:
        """Return all stored tuples matching the filter."""
        return tuple(t for t in self._tuples if filter.matches(t))

    def write(self, tuples: Iterable[RelationshipTuple]) -> int:
        """Add tuples to the store and return how many new tuples were inserted."""
        before = len(self._tuples)
        self._tuples.update(tuples)
        added = len(self._tuples) - before
        if added:
            self._generation += 1
        return added

    def delete(self, filter: RelationshipFilter) -> int:
        """Remove all stored tuples matching the filter and return the count."""
        matched = [t for t in self._tuples if filter.matches(t)]
        if matched:
            self._tuples.difference_update(matched)
            self._generation += 1
        return len(matched)
