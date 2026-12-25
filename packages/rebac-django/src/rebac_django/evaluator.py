from __future__ import annotations

from collections.abc import Iterable

from django.db import models
from rebac_core import Evaluator, Fields, FilterIR, ObjectRef, Schema, SubjectRef, TupleStore

from .compiler import compile_to_q
from .errors import PermissionDenied
from .fields import record_fields
from .registry import registry
from .store import DjangoTupleStore


def _row_fields(object_type: str, object_id: str) -> Fields | None:
    model = registry.model_for(object_type)
    if model is None:
        return None
    try:
        row: models.Model | None = model._base_manager.filter(pk=object_id).first()
    except ValueError:
        return None
    return None if row is None else record_fields(row)


def _subject_fields(subject: SubjectRef) -> Fields | None:
    return _row_fields(subject.subject_type, subject.subject_id)


def _object_fields(resource: ObjectRef) -> Fields | None:
    return _row_fields(resource.object_type, resource.object_id)


def _matching_subjects(subject_type: str, ir: FilterIR) -> Iterable[str]:
    model = registry.model_for(subject_type)
    if model is None:
        return ()
    rows = model._base_manager.filter(compile_to_q(ir, model=model)).values_list("pk", flat=True)
    return [str(pk) for pk in rows]


class ModelEvaluator(Evaluator):
    """Evaluator whose denials are also Django denials."""

    def _deny(self, resource_type: str, permission: str, resource_id: str | None) -> PermissionDenied:
        denied = super()._deny(resource_type, permission, resource_id)
        return PermissionDenied(permission=denied.permission, resource=denied.resource)


def model_evaluator(schema: Schema, store: TupleStore | None = None, *, max_depth: int = 16) -> Evaluator:
    """Build an evaluator that reads tuples and row facts through Django models."""
    return ModelEvaluator(
        schema,
        DjangoTupleStore() if store is None else store,
        max_depth=max_depth,
        subject_attributes=_subject_fields,
        record_fields=_object_fields,
        matching_subjects=_matching_subjects,
    )
