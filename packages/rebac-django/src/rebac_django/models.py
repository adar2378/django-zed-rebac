from __future__ import annotations

from typing import ClassVar

from django.db import models


class Relationship(models.Model):
    """Persisted relationship tuple linking a resource, relation, and subject."""

    object_type: models.CharField[str, str] = models.CharField(max_length=128)
    object_id: models.CharField[str, str] = models.CharField(max_length=128)
    relation: models.CharField[str, str] = models.CharField(max_length=128)
    subject_type: models.CharField[str, str] = models.CharField(max_length=128)
    subject_id: models.CharField[str, str] = models.CharField(max_length=128)
    subject_relation: models.CharField[str, str] = models.CharField(max_length=128, default="", blank=True)

    class Meta:
        """Database table, uniqueness constraint, and composite indexes."""

        app_label = "rebac_django"
        db_table = "rebac_tuple"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=[
                    "object_type",
                    "object_id",
                    "relation",
                    "subject_type",
                    "subject_id",
                    "subject_relation",
                ],
                name="rebac_tuple_unique",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=[
                    "object_type",
                    "relation",
                    "subject_type",
                    "subject_id",
                    "subject_relation",
                ],
                name="rebac_tuple_obj_idx",
            ),
            models.Index(
                fields=[
                    "subject_type",
                    "subject_id",
                    "subject_relation",
                    "object_type",
                    "relation",
                ],
                name="rebac_tuple_sub_idx",
            ),
        ]
