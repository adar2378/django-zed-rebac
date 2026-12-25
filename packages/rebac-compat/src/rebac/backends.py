from __future__ import annotations

from rebac_core import Evaluator
from rebac_django import get_evaluator, registry


def backend() -> Evaluator:
    """Return the active ReBAC evaluator."""
    return get_evaluator()


def reset_backend() -> None:
    """Clear the active ReBAC evaluator without clearing registered models."""
    registry.reset_evaluator()


__all__ = [
    "backend",
    "reset_backend",
]
