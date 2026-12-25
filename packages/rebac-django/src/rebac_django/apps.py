from __future__ import annotations

from django.apps import AppConfig, apps
from django.core import checks
from django.db import models
from django.db.models import options as model_options
from django.db.models.signals import class_prepared

from .registry import registry

model_options.DEFAULT_NAMES = tuple(
    dict.fromkeys(
        (
            *model_options.DEFAULT_NAMES,
            "rebac_resource_type",
            "rebac_display_fields",
            "rebac_id_attr",
            "rebac_subject_relation",
        )
    )
)


def _register_declared(sender: type[models.Model], **kwargs: object) -> None:
    registry.register_declared(sender)


# Models load before any AppConfig.ready(), so the receiver must connect on import.
class_prepared.connect(_register_declared, dispatch_uid="rebac_django.register_declared")


class RebacDjangoConfig(AppConfig):
    """Django AppConfig registering ReBAC system checks and declared resource models."""

    name = "rebac_django"
    label = "rebac_django"

    def ready(self) -> None:
        """Register system checks and any model prepared before this package was imported."""
        from .checks import check_composite_indexes, check_model_tiers

        checks.register(check_model_tiers)
        checks.register(check_composite_indexes)
        for model in apps.get_models():
            registry.register_declared(model)
