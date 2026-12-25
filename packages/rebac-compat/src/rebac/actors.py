from __future__ import annotations

from contextlib import AbstractContextManager

from django.conf import settings
from django.db import models
from django.http import HttpRequest
from rebac_core import (
    ANONYMOUS,
    Actor,
    AnonymousActor,
    AuthContext,
    SubjectRef,
    SystemActor,
    allow_internal,
    current_actor,
    current_context,
    current_sudo_reason,
    evaluator_scope,
    is_anonymous_actor,
    is_sudo,
    is_system_actor,
    system_context,
)
from rebac_core import actor_context as core_actor_context
from rebac_django import model_resource_type

sudo = system_context


def anonymous_actor() -> AnonymousActor:
    """Return the singleton anonymous actor."""
    return ANONYMOUS


def user_subject_type() -> str:
    """Return the configured ReBAC subject type for Django users."""
    return str(getattr(settings, "REBAC_USER_SUBJECT_TYPE", "auth/user"))


def bearer_token(request: HttpRequest) -> str:
    """Return the Authorization header's Bearer credential, or an empty string."""
    scheme, _, token = request.META.get("HTTP_AUTHORIZATION", "").strip().partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def to_subject_ref(actor: object) -> SubjectRef:
    """Convert a SubjectRef, string, or Django model instance into a SubjectRef."""
    if isinstance(actor, SubjectRef):
        return actor
    if isinstance(actor, str):
        return SubjectRef.parse(actor)
    if isinstance(actor, models.Model):
        subject_type = model_resource_type(type(actor))
        if subject_type is None and getattr(actor, "is_authenticated", None) is not None:
            subject_type = user_subject_type()
        if subject_type is None:
            raise ValueError(f"Cannot resolve subject type for model {type(actor).__name__!r}")
        pk: object = actor.pk
        if pk is None:
            raise ValueError(f"Cannot build SubjectRef for unsaved {type(actor).__name__!r} instance")
        return SubjectRef.of(subject_type, pk, getattr(actor._meta, "rebac_subject_relation", ""))
    raise TypeError(f"Expected SubjectRef, str, or Django model, got {type(actor).__name__}")


def to_actor(actor: object) -> Actor:
    """Convert an actor, user, model instance, or string into the actor ReBAC evaluates."""
    if isinstance(actor, (SubjectRef, AnonymousActor, SystemActor)):
        return actor
    return ANONYMOUS if getattr(actor, "is_anonymous", False) is True else to_subject_ref(actor)


def actor_context(actor: object) -> AbstractContextManager[AuthContext]:
    """Bind an actor, user, or model instance to the current execution context."""
    return core_actor_context(to_actor(actor))


__all__ = [
    "actor_context",
    "allow_internal",
    "anonymous_actor",
    "bearer_token",
    "current_actor",
    "current_context",
    "current_sudo_reason",
    "evaluator_scope",
    "is_anonymous_actor",
    "is_sudo",
    "is_system_actor",
    "sudo",
    "system_context",
    "to_actor",
    "to_subject_ref",
    "user_subject_type",
]
