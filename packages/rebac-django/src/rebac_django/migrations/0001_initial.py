from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from django.db import migrations, models
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    """Initial migration creating the rebac_tuple table and composite indexes."""

    initial = True
    dependencies: ClassVar[Sequence[tuple[str, str]]] = []

    operations: ClassVar[Sequence[Operation]] = [
        migrations.CreateModel(
            name="Relationship",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("object_type", models.CharField(max_length=128)),
                ("object_id", models.CharField(max_length=128)),
                ("relation", models.CharField(max_length=128)),
                ("subject_type", models.CharField(max_length=128)),
                ("subject_id", models.CharField(max_length=128)),
                ("subject_relation", models.CharField(blank=True, default="", max_length=128)),
            ],
            options={
                "db_table": "rebac_tuple",
            },
        ),
        migrations.AddConstraint(
            model_name="relationship",
            constraint=models.UniqueConstraint(
                fields=(
                    "object_type",
                    "object_id",
                    "relation",
                    "subject_type",
                    "subject_id",
                    "subject_relation",
                ),
                name="rebac_tuple_unique",
            ),
        ),
        migrations.AddIndex(
            model_name="relationship",
            index=models.Index(
                fields=(
                    "object_type",
                    "relation",
                    "subject_type",
                    "subject_id",
                    "subject_relation",
                ),
                name="rebac_tuple_obj_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="relationship",
            index=models.Index(
                fields=(
                    "subject_type",
                    "subject_id",
                    "subject_relation",
                    "object_type",
                    "relation",
                ),
                name="rebac_tuple_sub_idx",
            ),
        ),
    ]
