from __future__ import annotations

import rebac_core
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied


class PermissionDenied(rebac_core.PermissionDenied, DjangoPermissionDenied):
    """A ReBAC denial that Django's own 403 handling recognizes."""


__all__ = ["PermissionDenied"]
