"""Compatibility facade over rebac-core and rebac-django."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from rebac_core import AuthContext, Evaluator, MemoryTupleStore, Schema, Tier, TupleStore
from rebac_django import ActorMiddleware, get_evaluator, registry

from .actors import (
    actor_context,
    allow_internal,
    anonymous_actor,
    bearer_token,
    current_actor,
    current_context,
    current_sudo_reason,
    evaluator_scope,
    is_anonymous_actor,
    is_sudo,
    is_system_actor,
    sudo,
    system_context,
    to_actor,
    to_subject_ref,
    user_subject_type,
)
from .backends import backend, reset_backend
from .errors import (
    MissingActorError,
    NoActorError,
    NoActorResolvedError,
    PermissionDenied,
    RebacError,
    SchemaError,
    TierViolationError,
)
from .field_visibility import check_field_access, gated_read_fields, redacted_fields
from .relationships import (
    delete_relationship,
    delete_relationships,
    resolve_subjects,
    write_relationships,
)
from .resources import (
    GenericTarget,
    canonical_model,
    generic_target,
    model_for_resource_type,
    model_for_subject_type,
    model_resource_type,
    stores_rows,
    to_object_ref,
)
from .roles import ROLE_RELATION, ROLE_TYPE_SUFFIX, grant, is_role_type, revoke
from .schema import parse_zed, resolve_schema_path
from .testing import check_permission
from .types import (
    ANONYMOUS,
    Actor,
    ActorLike,
    AnonymousActor,
    ObjectRef,
    RelationshipFilter,
    RelationshipTuple,
    SubjectRef,
    SystemActor,
)

if TYPE_CHECKING:
    from rebac_django.models import Relationship
    from rebac_django.querysets import RebacManager, RebacMixin, RebacQuerySet
    from rebac_django.store import DjangoTupleStore

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "DjangoTupleStore": ("rebac_django.store", "DjangoTupleStore"),
    "RebacManager": ("rebac_django.querysets", "RebacManager"),
    "RebacMixin": ("rebac_django.querysets", "RebacMixin"),
    "RebacQuerySet": ("rebac_django.querysets", "RebacQuerySet"),
    "Relationship": ("rebac_django.models", "Relationship"),
}


def __getattr__(name: str) -> object:
    """Lazily import model-dependent exports after Django app registry initialization."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    return getattr(import_module(mod_name), attr)


__all__ = [
    "ANONYMOUS",
    "ROLE_RELATION",
    "ROLE_TYPE_SUFFIX",
    "Actor",
    "ActorLike",
    "ActorMiddleware",
    "AnonymousActor",
    "AuthContext",
    "DjangoTupleStore",
    "Evaluator",
    "GenericTarget",
    "MemoryTupleStore",
    "MissingActorError",
    "NoActorError",
    "NoActorResolvedError",
    "ObjectRef",
    "PermissionDenied",
    "RebacError",
    "RebacManager",
    "RebacMixin",
    "RebacQuerySet",
    "Relationship",
    "RelationshipFilter",
    "RelationshipTuple",
    "Schema",
    "SchemaError",
    "SubjectRef",
    "SystemActor",
    "Tier",
    "TierViolationError",
    "TupleStore",
    "actor_context",
    "allow_internal",
    "anonymous_actor",
    "backend",
    "bearer_token",
    "canonical_model",
    "check_field_access",
    "check_permission",
    "current_actor",
    "current_context",
    "current_sudo_reason",
    "delete_relationship",
    "delete_relationships",
    "evaluator_scope",
    "gated_read_fields",
    "generic_target",
    "get_evaluator",
    "grant",
    "is_anonymous_actor",
    "is_role_type",
    "is_sudo",
    "is_system_actor",
    "model_for_resource_type",
    "model_for_subject_type",
    "model_resource_type",
    "parse_zed",
    "redacted_fields",
    "registry",
    "reset_backend",
    "resolve_schema_path",
    "resolve_subjects",
    "revoke",
    "stores_rows",
    "sudo",
    "system_context",
    "to_actor",
    "to_object_ref",
    "to_subject_ref",
    "user_subject_type",
    "write_relationships",
]
