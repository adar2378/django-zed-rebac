from __future__ import annotations

from dataclasses import dataclass
from typing import TypeGuard


@dataclass(frozen=True)
class SubjectRef:
    """Reference to a subject or userset (`type:id` or `type:id#relation`)."""

    subject_type: str
    subject_id: str
    optional_relation: str = ""

    @classmethod
    def parse(cls, value: str) -> SubjectRef:
        """Parse a `type:id` or `type:id#relation` string into a SubjectRef."""
        if ":" not in value:
            raise ValueError(f"Invalid subject reference: {value!r}")
        subject_type, rest = value.split(":", 1)
        if "#" in rest:
            subject_id, optional_relation = rest.split("#", 1)
            if not optional_relation:
                raise ValueError(f"Invalid subject reference: {value!r}")
        else:
            subject_id, optional_relation = rest, ""
        if not subject_type or not subject_id:
            raise ValueError(f"Invalid subject reference: {value!r}")
        return cls(subject_type, subject_id, optional_relation)

    @classmethod
    def of(
        cls,
        subject_type: str,
        subject_id: object,
        optional_relation: str = "",
    ) -> SubjectRef:
        """Construct a SubjectRef from a type, identifier, and optional relation."""
        return cls(subject_type, str(subject_id), optional_relation)

    @property
    def is_wildcard(self) -> bool:
        """Return True if this subject matches any identifier of its type."""
        return self.subject_id == "*"

    def __str__(self) -> str:
        """Format as `type:id` or `type:id#relation`."""
        base = f"{self.subject_type}:{self.subject_id}"
        return f"{base}#{self.optional_relation}" if self.optional_relation else base


@dataclass(frozen=True)
class ObjectRef:
    """Reference to a resource object (`type:id`)."""

    object_type: str
    object_id: str

    @classmethod
    def parse(cls, value: str) -> ObjectRef:
        """Parse a `type:id` string into an ObjectRef."""
        if ":" not in value:
            raise ValueError(f"Invalid object reference: {value!r}")
        object_type, object_id = value.split(":", 1)
        if not object_type or not object_id:
            raise ValueError(f"Invalid object reference: {value!r}")
        return cls(object_type, object_id)

    @classmethod
    def of(cls, object_type: str, object_id: object) -> ObjectRef:
        """Construct an ObjectRef from a type and identifier."""
        return cls(object_type, str(object_id))

    def __str__(self) -> str:
        """Format as `type:id`."""
        return f"{self.object_type}:{self.object_id}"


@dataclass(frozen=True)
class RelationshipTuple:
    """Directed relationship edge linking a resource and relation to a subject."""

    resource: ObjectRef
    relation: str
    subject: SubjectRef

    def __str__(self) -> str:
        """Format in Zanzibar notation (`resource#relation@subject`)."""
        return f"{self.resource}#{self.relation}@{self.subject}"


@dataclass
class RelationshipFilter:
    """Predicate matching relationship tuples on any subset of fields."""

    object_type: str | None = None
    object_id: str | None = None
    relation: str | None = None
    subject_type: str | None = None
    subject_id: str | None = None
    subject_ids: frozenset[str] | None = None
    subject_relation: str | None = None

    def matches(self, tuple: RelationshipTuple) -> bool:
        """Return True if all specified filter fields match the given tuple."""
        if self.subject_ids is not None and tuple.subject.subject_id not in self.subject_ids:
            return False
        checks = (
            (self.object_type, tuple.resource.object_type),
            (self.object_id, tuple.resource.object_id),
            (self.relation, tuple.relation),
            (self.subject_type, tuple.subject.subject_type),
            (self.subject_id, tuple.subject.subject_id),
            (self.subject_relation, tuple.subject.optional_relation),
        )
        return all(expected is None or actual == expected for expected, actual in checks)


@dataclass
class AnonymousActor:
    """Unauthenticated actor with no subject identity."""


@dataclass
class SystemActor:
    """Elevated system actor carrying an audit reason."""

    reason: str = ""


Actor = SubjectRef | AnonymousActor | SystemActor

ANONYMOUS = AnonymousActor()


def is_anonymous_actor(actor: object) -> TypeGuard[AnonymousActor]:
    """Return True if actor is an AnonymousActor."""
    return isinstance(actor, AnonymousActor)


def is_system_actor(actor: object) -> TypeGuard[SystemActor]:
    """Return True if actor is a SystemActor."""
    return isinstance(actor, SystemActor)
