from __future__ import annotations

from rebac_core import ObjectRef, RelationshipTuple

from .actors import to_subject_ref
from .relationships import delete_relationship, write_relationships

ROLE_RELATION = "member"
ROLE_INCLUDES_RELATION = "includes"
ROLE_TYPE_SUFFIX = "/role"


def is_role_type(resource_type: str) -> bool:
    """Return True if resource_type represents a role resource."""
    return resource_type.endswith(ROLE_TYPE_SUFFIX)


def _role_tuple(actor: object, role: str | ObjectRef) -> RelationshipTuple:
    target = ObjectRef.parse(role) if isinstance(role, str) else role
    subject = to_subject_ref(actor)
    return RelationshipTuple(resource=target, relation=ROLE_RELATION, subject=subject)


def grant(*, actor: object, role: str | ObjectRef) -> int:
    """Grant actor membership in role."""
    return write_relationships([_role_tuple(actor, role)])


def revoke(*, actor: object, role: str | ObjectRef) -> int:
    """Revoke actor membership in role."""
    return delete_relationship(_role_tuple(actor, role))


__all__ = [
    "ROLE_INCLUDES_RELATION",
    "ROLE_RELATION",
    "ROLE_TYPE_SUFFIX",
    "grant",
    "is_role_type",
    "revoke",
]
