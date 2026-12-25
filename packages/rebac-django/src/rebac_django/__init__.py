"""Thin Django and PostgreSQL adapter for rebac-core."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from .apps import RebacDjangoConfig
from .compiler import compile_to_q, drop_required_guards, is_allow_all, is_allow_none
from .errors import PermissionDenied
from .fields import extract_record_fields, record_fields
from .middleware import ActorMiddleware
from .registry import (
    ResourceRegistry,
    get_evaluator,
    model_for_resource_type,
    model_resource_type,
    registry,
)

if TYPE_CHECKING:
    from .checks import check_composite_indexes, check_model_tiers
    from .evaluator import model_evaluator
    from .models import Relationship
    from .querysets import RebacManager, RebacMixin, RebacQuerySet, consistent_read
    from .store import DjangoTupleStore

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "DjangoTupleStore": (".store", "DjangoTupleStore"),
    "RebacManager": (".querysets", "RebacManager"),
    "RebacMixin": (".querysets", "RebacMixin"),
    "RebacQuerySet": (".querysets", "RebacQuerySet"),
    "Relationship": (".models", "Relationship"),
    "check_composite_indexes": (".checks", "check_composite_indexes"),
    "check_model_tiers": (".checks", "check_model_tiers"),
    "consistent_read": (".querysets", "consistent_read"),
    "model_evaluator": (".evaluator", "model_evaluator"),
}


def __getattr__(name: str) -> object:
    """Lazily import model-dependent exports after Django app registry initialization."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    return getattr(import_module(mod_name, __name__), attr)


__all__ = [
    "ActorMiddleware",
    "DjangoTupleStore",
    "PermissionDenied",
    "RebacDjangoConfig",
    "RebacManager",
    "RebacMixin",
    "RebacQuerySet",
    "Relationship",
    "ResourceRegistry",
    "check_composite_indexes",
    "check_model_tiers",
    "compile_to_q",
    "consistent_read",
    "drop_required_guards",
    "extract_record_fields",
    "get_evaluator",
    "is_allow_all",
    "is_allow_none",
    "model_evaluator",
    "model_for_resource_type",
    "model_resource_type",
    "record_fields",
    "registry",
]
