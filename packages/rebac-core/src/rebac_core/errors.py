from __future__ import annotations


class RebacError(Exception):
    """Base exception for ReBAC errors."""


class PermissionDenied(RebacError):
    """Raised when an actor lacks permission to access a resource."""

    def __init__(
        self,
        message: str | None = None,
        permission: str | None = None,
        resource: object | None = None,
    ) -> None:
        """Initialize with an optional message, permission name, and resource."""
        self.permission = permission
        self.resource = resource
        if message is None:
            parts = ["Permission denied"]
            if permission:
                parts.append(f"permission={permission!r}")
            if resource is not None:
                parts.append(f"resource={resource!r}")
            message = ": ".join(parts) if len(parts) > 1 else parts[0]
        super().__init__(message)


class MissingActorError(RebacError):
    """Raised when an authorization check runs without an active actor."""


class SchemaError(RebacError):
    """Raised when a ReBAC schema definition is invalid."""


class TierViolationError(RebacError):
    """Raised when a permission violates its declared evaluation tier."""
