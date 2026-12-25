from __future__ import annotations

from rebac_core import (
    ANONYMOUS,
    Actor,
    AnonymousActor,
    ObjectRef,
    RelationshipFilter,
    RelationshipTuple,
    SubjectRef,
    SystemActor,
)

ActorLike = Actor | object

__all__ = [
    "ANONYMOUS",
    "Actor",
    "ActorLike",
    "AnonymousActor",
    "ObjectRef",
    "RelationshipFilter",
    "RelationshipTuple",
    "SubjectRef",
    "SystemActor",
]
