from __future__ import annotations

from os import PathLike
from pathlib import Path
from typing import cast

from django.apps import AppConfig
from rebac_core import (
    AllowedSubject,
    AttributeBinding,
    Binding,
    ConstBinding,
    Definition,
    FieldBinding,
    LineageBinding,
    PermArrow,
    PermBinOp,
    PermExpr,
    Permission,
    PermNil,
    PermRef,
    Relation,
    Schema,
    field_gated_actions,
    find_permission,
    find_relation,
    merge_schemas,
    parse_zed,
    subject_allowed_by_relation,
)


def resolve_schema_path(app_config: AppConfig) -> Path | None:
    """Return the file AppConfig.rebac_schema names, or permissions.zed by default; None when missing."""
    declared = cast(str | PathLike[str] | None, getattr(app_config, "rebac_schema", None))
    path = Path(app_config.path) / ("permissions.zed" if declared is None else declared)
    if path.is_dir():
        raise IsADirectoryError(f"REBAC schema source is not a file: {path}")
    return path if path.is_file() else None


__all__ = [
    "AllowedSubject",
    "AttributeBinding",
    "Binding",
    "ConstBinding",
    "Definition",
    "FieldBinding",
    "LineageBinding",
    "PermArrow",
    "PermBinOp",
    "PermExpr",
    "PermNil",
    "PermRef",
    "Permission",
    "Relation",
    "Schema",
    "field_gated_actions",
    "find_permission",
    "find_relation",
    "merge_schemas",
    "parse_zed",
    "resolve_schema_path",
    "subject_allowed_by_relation",
]
