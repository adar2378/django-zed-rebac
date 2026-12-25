from __future__ import annotations

from rebac_core import (
    MissingActorError,
    RebacError,
    SchemaError,
    TierViolationError,
)
from rebac_django import PermissionDenied

NoActorError = MissingActorError
NoActorResolvedError = MissingActorError

__all__ = [
    "MissingActorError",
    "NoActorError",
    "NoActorResolvedError",
    "PermissionDenied",
    "RebacError",
    "SchemaError",
    "TierViolationError",
]
