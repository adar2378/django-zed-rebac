from __future__ import annotations

from collections.abc import Iterable

from django.db import models
from rebac_core import RelationshipFilter, RelationshipTuple, SubjectRef
from rebac_django import get_evaluator

from .resources import model_for_subject_type


def resolve_subjects(refs: Iterable[SubjectRef]) -> dict[SubjectRef, models.Model]:
    """Return the stored row each reference names, omitting unknown types and missing rows."""
    by_type: dict[str, set[SubjectRef]] = {}
    for ref in refs:
        by_type.setdefault(ref.subject_type, set()).add(ref)
    found: dict[SubjectRef, models.Model] = {}
    for subject_type, named in by_type.items():
        mapping = model_for_subject_type(subject_type)
        if mapping is None:
            continue
        rows = mapping[0]._base_manager.filter(pk__in={ref.subject_id for ref in named})
        by_id = {str(row.pk): row for row in rows}
        found |= {ref: by_id[ref.subject_id] for ref in named if ref.subject_id in by_id}
    return found


def write_relationships(writes: Iterable[RelationshipTuple]) -> int:
    """Write relationship tuples through the active ReBAC evaluator."""
    return get_evaluator().write(writes)


def delete_relationship(tuple_: RelationshipTuple) -> int:
    """Delete a single exact relationship tuple through the active ReBAC evaluator."""
    filt = RelationshipFilter(
        object_type=tuple_.resource.object_type,
        object_id=tuple_.resource.object_id,
        relation=tuple_.relation,
        subject_type=tuple_.subject.subject_type,
        subject_id=tuple_.subject.subject_id,
        subject_relation=tuple_.subject.optional_relation,
    )
    return get_evaluator().delete(filt)


def delete_relationships(filter_: RelationshipFilter) -> int:
    """Delete relationship tuples matching filter_ through the active ReBAC evaluator."""
    return get_evaluator().delete(filter_)


__all__ = [
    "delete_relationship",
    "delete_relationships",
    "resolve_subjects",
    "write_relationships",
]
