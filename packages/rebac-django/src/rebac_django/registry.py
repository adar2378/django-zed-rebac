from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db import models
from rebac_core import (
    Evaluator,
    FieldBinding,
    RebacError,
    Schema,
    SchemaError,
    Tier,
    merge_schemas,
    parse_zed,
)


@dataclass
class ResolvedField:
    """Final step of a relation path, with the model that declares it."""

    model: type[models.Model]
    field: object
    generic_key: tuple[str, str] | None
    """Content-type and object-id field names when the step is a generic foreign key."""


def resolve_field(model: type[models.Model], path: str) -> ResolvedField | None:
    """Resolve a dotted or double-underscore path to its final Django field, or None."""
    *steps, name = path.replace("__", ".").split(".")
    for step in steps:
        try:
            related = model._meta.get_field(step).related_model
        except FieldDoesNotExist:
            return None
        if not isinstance(related, type):
            return None
        model = related
    if name == "pk":
        return ResolvedField(model, model._meta.pk, None)
    try:
        field: object = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    key = getattr(field, "ct_field", None), getattr(field, "fk_field", None)
    generic = (key[0], key[1]) if isinstance(key[0], str) and isinstance(key[1], str) else None
    return ResolvedField(model, field, generic)


class ResourceRegistry:
    """Registry mapping Django models to ReBAC resource types and the active evaluator."""

    def __init__(self) -> None:
        """Initialize an empty resource registry."""
        self._model_to_type: dict[type[models.Model], str] = {}
        self._type_to_model: dict[str, type[models.Model]] = {}
        self._model_max_tier: dict[type[models.Model], Tier | None] = {}
        self._evaluator: Evaluator | None = None

    def register(
        self,
        model: type[models.Model],
        resource_type: str,
        *,
        max_tier: Tier | None = None,
    ) -> None:
        """Register a Django model with a ReBAC resource type and optional maximum tier."""
        existing_type = self._model_to_type.get(model)
        if existing_type is not None:
            if existing_type != resource_type or self._model_max_tier.get(model) != max_tier:
                raise ValueError(
                    f"Model {model!r} is already registered as {existing_type!r} "
                    f"(max_tier={self._model_max_tier.get(model)!r})"
                )
            return

        existing_model = self._type_to_model.get(resource_type)
        if existing_model is not None and existing_model is not model:
            raise ValueError(
                f"Resource type {resource_type!r} is already registered to {existing_model!r}"
            )

        self._model_to_type[model] = resource_type
        self._type_to_model[resource_type] = model
        self._model_max_tier[model] = max_tier
        if self._evaluator is not None:
            _mark_generic(self._evaluator.schema, resource_type, model)

    def register_declared(self, model: type[models.Model]) -> None:
        """Register a concrete model of the global app registry that declares a resource type."""
        meta = model._meta
        if meta.abstract or meta.proxy or meta.apps is not apps or model in self._model_to_type:
            return
        resource_type: str = getattr(meta, "rebac_resource_type", "") or model.__dict__.get(
            "rebac_resource_type", ""
        )
        if not resource_type:
            return
        if getattr(meta, "rebac_id_attr", "pk") != "pk":
            raise ImproperlyConfigured(f"{meta.label}: Meta.rebac_id_attr supports only 'pk'.")
        self.register(model, resource_type, max_tier=getattr(model, "rebac_max_tier", None))

    def resource_type_for(self, model: type[models.Model]) -> str | None:
        """Return the registered resource type for a model, or None."""
        return self._model_to_type.get(model)

    def model_for(self, resource_type: str) -> type[models.Model] | None:
        """Return the registered model for a resource type, or None."""
        return self._type_to_model.get(resource_type)

    def max_tier_for(self, model: type[models.Model]) -> Tier | None:
        """Return the registered maximum tier for a model, or None."""
        return self._model_max_tier.get(model)

    def registered_models(self) -> dict[str, type[models.Model]]:
        """Return a mapping of registered resource types to Django models."""
        return dict(self._type_to_model)

    def set_evaluator(self, evaluator: Evaluator) -> None:
        """Set the active evaluator, marking relations bound to generic foreign keys."""
        for resource_type, model in self._type_to_model.items():
            _mark_generic(evaluator.schema, resource_type, model)
        self._evaluator = evaluator

    def reset_evaluator(self) -> None:
        """Clear the active ReBAC evaluator while preserving registered models."""
        self._evaluator = None

    def get_evaluator(self) -> Evaluator:
        """Return the active ReBAC evaluator or raise RebacError if unconfigured."""
        if self._evaluator is None:
            raise RebacError("No ReBAC evaluator configured.")
        return self._evaluator

    def clear(self) -> None:
        """Clear all registered models and reset the active evaluator."""
        self._model_to_type.clear()
        self._type_to_model.clear()
        self._model_max_tier.clear()
        self._evaluator = None

    def discover_app_schemas(
        self,
        filename: str = "permissions.zed",
        ext_filename: str = "permissions.extends.zed",
    ) -> Schema:
        """Discover, parse, and merge Zed schema files across installed Django apps."""
        configs = sorted(apps.get_app_configs(), key=lambda c: c.label)
        schemas: list[Schema] = []
        for target in (filename, ext_filename):
            for config in configs:
                path = Path(config.path) / target
                if path.is_file():
                    try:
                        schemas.append(parse_zed(path.read_text(encoding="utf-8")))
                    except SchemaError as exc:
                        raise SchemaError(f"{path}: {exc}") from exc
        return merge_schemas(schemas)


def _mark_generic(schema: Schema, resource_type: str, model: type[models.Model]) -> None:
    defn = schema.get_definition(resource_type)
    for relation in defn.relations.values() if defn is not None else ():
        if isinstance(relation.binding, FieldBinding):
            resolved = resolve_field(model, relation.binding.path)
            relation.binding.generic = resolved is not None and resolved.generic_key is not None


registry = ResourceRegistry()


def model_resource_type(model: type[models.Model] | models.Model) -> str | None:
    """Return the registered resource type for a model, or for a row of it, from the global registry."""
    return registry.resource_type_for(type(model) if isinstance(model, models.Model) else model)


def model_for_resource_type(resource_type: str) -> type[models.Model] | None:
    """Return the registered model for a resource type from the global registry."""
    return registry.model_for(resource_type)


def get_evaluator() -> Evaluator:
    """Return the active ReBAC evaluator from the global registry."""
    return registry.get_evaluator()
