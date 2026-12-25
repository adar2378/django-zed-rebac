"""Zed schema AST, recursive-descent parser, merging, and introspection."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, cast

from .errors import SchemaError
from .filter_ir import Scalar
from .types import SubjectRef

_BINDING_RE = re.compile(r"^rebac:(field|const|attribute|lineage)\s*=\s*(.+)$")


@dataclass
class FieldBinding:
    """Relation backed by a model field or relation path and optional row filters."""

    path: str
    filters: tuple[tuple[str, Scalar], ...] = ()
    generic: bool = False
    """Whether path names an object of any type, so its type must be matched too."""


@dataclass
class ConstBinding:
    """Relation backed by a constant target identifier and optional row filters."""

    value: str
    filters: tuple[tuple[str, Scalar], ...] = ()


@dataclass
class AttributeBinding:
    """Relation backed by a model attribute match."""

    field: str
    value: Scalar | None = None
    resource: str = ""
    filters: tuple[tuple[str, Scalar], ...] = ()


@dataclass
class LineageBinding:
    """Relation from a row to itself and its ancestors, read from a maintained path column."""

    parent: str
    path: str = "path"
    scope: tuple[str, ...] = ()


Binding = FieldBinding | ConstBinding | AttributeBinding | LineageBinding


@dataclass
class AllowedSubject:
    """Single allowed subject type reference on a relation."""

    subject_type: str
    relation: str = ""
    wildcard: bool = False
    subject_id: str = ""


@dataclass
class Relation:
    """Named relation on a schema definition."""

    name: str
    allowed_subjects: tuple[AllowedSubject, ...]
    binding: Binding | None = None


@dataclass
class PermNil:
    """Empty permission expression (grants nothing)."""


@dataclass
class PermRef:
    """Reference to a local relation or permission."""

    name: str


@dataclass
class PermArrow:
    """Tuple-to-userset traversal (relation->permission)."""

    relation: str
    permission: str


@dataclass
class PermBinOp:
    """Binary set operation over two permission expressions."""

    op: Literal["+", "&", "-"]
    left: PermExpr
    right: PermExpr


PermExpr = PermNil | PermRef | PermArrow | PermBinOp


@dataclass
class Permission:
    """Named permission expression on a schema definition."""

    name: str
    expr: PermExpr


@dataclass
class Definition:
    """Object type definition containing relations and permissions."""

    name: str
    relations: dict[str, Relation]
    permissions: dict[str, Permission]


@dataclass
class Schema:
    """Parsed ReBAC schema composed of object definitions."""

    definitions: dict[str, Definition]

    def get_definition(self, name: str) -> Definition | None:
        """Return the definition for the given type name, or None."""
        return self.definitions.get(name)

    def merge(self, other: Schema) -> Schema:
        """Return a new schema merging this schema with another."""
        return merge_schemas((self, other))


def _merge_relations(base: Relation, ext: Relation) -> Relation:
    subjects = list(base.allowed_subjects)
    for subject in ext.allowed_subjects:
        if subject not in subjects:
            subjects.append(subject)
    binding = ext.binding if ext.binding is not None else base.binding
    return Relation(name=base.name, allowed_subjects=tuple(subjects), binding=binding)


def _merge_permissions(base: Permission, ext: Permission) -> Permission:
    if isinstance(base.expr, PermNil):
        return ext
    if isinstance(ext.expr, PermNil):
        return base
    return Permission(name=base.name, expr=PermBinOp("+", base.expr, ext.expr))


def _merge_definitions(base: Definition, ext: Definition) -> Definition:
    relations = dict(base.relations)
    for name, rel in ext.relations.items():
        relations[name] = _merge_relations(relations[name], rel) if name in relations else rel

    permissions = dict(base.permissions)
    for name, perm in ext.permissions.items():
        permissions[name] = _merge_permissions(permissions[name], perm) if name in permissions else perm

    if overlap := sorted(relations.keys() & permissions.keys()):
        raise SchemaError(f"Definition {base.name!r} has colliding relation and permission names: {overlap}")

    return Definition(name=base.name, relations=relations, permissions=permissions)


def merge_schemas(schemas: Iterable[Schema]) -> Schema:
    """Merge multiple schemas, combining extended definitions additively."""
    merged: dict[str, Definition] = {}
    for schema in schemas:
        for name, defn in schema.definitions.items():
            merged[name] = _merge_definitions(merged[name], defn) if name in merged else Definition(
                name=defn.name,
                relations=dict(defn.relations),
                permissions=dict(defn.permissions),
            )
    return Schema(definitions=merged)


def find_permission(schema: Schema, def_name: str, perm_name: str) -> Permission | None:
    """Return the named permission on a definition, or None if missing."""
    defn = schema.get_definition(def_name)
    return defn.permissions.get(perm_name) if defn is not None else None


def find_relation(schema: Schema, def_name: str, rel_name: str) -> Relation | None:
    """Return the named relation on a definition, or None if missing."""
    defn = schema.get_definition(def_name)
    return defn.relations.get(rel_name) if defn is not None else None


def field_gated_actions(schema: Schema, def_name: str, prefix: str = "read__") -> dict[str, str]:
    """Return a mapping of field name to permission name for prefixed permissions."""
    defn = schema.get_definition(def_name)
    if defn is None:
        return {}
    return {
        name.removeprefix(prefix): name
        for name in defn.permissions
        if name.startswith(prefix) and len(name) > len(prefix)
    }


def subject_allowed_by_relation(relation: Relation, subject: SubjectRef) -> bool:
    """Return whether the subject reference is allowed by the relation."""
    for allowed in relation.allowed_subjects:
        if allowed.subject_type != subject.subject_type:
            continue
        if subject.is_wildcard:
            if allowed.wildcard and not subject.optional_relation:
                return True
        elif (
            not allowed.wildcard
            and allowed.relation == subject.optional_relation
            and (not allowed.subject_id or allowed.subject_id == subject.subject_id)
        ):
            return True
    return False


_SINGLE_TOKENS = {
    "{": "LBRACE",
    "}": "RBRACE",
    "(": "LPAREN",
    ")": "RPAREN",
    ":": "COLON",
    "|": "PIPE",
    "#": "HASH",
    "*": "STAR",
    "=": "EQ",
    "+": "PLUS",
    "&": "AMP",
    "/": "SLASH",
}


@dataclass
class _Token:
    kind: str
    value: str
    line: int
    extra: str = ""


def _tokenize(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    i = 0
    n = len(text)
    line = 1

    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
        elif ch == "\n":
            line += 1
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            end = text.find("\n", i + 2)
            comment = text[i + 2 : n if end == -1 else end].strip()
            if match := _BINDING_RE.match(comment):
                tokens.append(_Token("BINDING", match.group(1), line, match.group(2).strip()))
            i = n if end == -1 else end
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                raise SchemaError(f"Line {line}: unterminated block comment")
            line += text.count("\n", i + 2, end)
            i = end + 2
        elif ch == "-" and i + 1 < n and text[i + 1] == ">":
            tokens.append(_Token("ARROW", "->", line))
            i += 2
        elif ch == "-":
            tokens.append(_Token("MINUS", "-", line))
            i += 1
        elif ch in _SINGLE_TOKENS:
            tokens.append(_Token(_SINGLE_TOKENS[ch], ch, line))
            i += 1
        elif ch.isalpha() or ch == "_":
            start = i
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
            tokens.append(_Token("IDENT", text[start:i], line))
        else:
            raise SchemaError(f"Line {line}: unexpected character {ch!r}")

    tokens.append(_Token("EOF", "", line))
    return tokens


def _coerce_scalar(val: object, line: int, label: str) -> Scalar:
    if isinstance(val, (bool, int, str)):
        return val
    raise SchemaError(f"Line {line}: {label} must be a string, int, or bool")


def _parse_filters(raw_filters: object, line: int, kind: str) -> tuple[tuple[str, Scalar], ...]:
    if not isinstance(raw_filters, dict):
        raise SchemaError(f"Line {line}: rebac:{kind} 'filters' must be an object")
    items = cast(dict[str, object], raw_filters)
    return tuple((k, _coerce_scalar(v, line, f"rebac:{kind} filter {k!r}")) for k, v in sorted(items.items()))


def _parse_shorthand_scalar(raw: str) -> Scalar | None:
    stripped = raw.strip()
    if not stripped:
        return None
    if stripped == "true":
        return True
    if stripped == "false":
        return False
    return stripped


def _parse_lineage(data: dict[str, object], line: int) -> LineageBinding:
    if unknown := sorted(data.keys() - {"parent", "path", "scope", "width"}):
        raise SchemaError(f"Line {line}: rebac:lineage has unknown keys {unknown}")
    parent, path = data.get("parent"), data.get("path", "path")
    if not isinstance(parent, str) or not parent or not isinstance(path, str) or not path:
        raise SchemaError(f"Line {line}: rebac:lineage requires non-empty 'parent' and 'path' names")
    scope = data.get("scope", [])
    if not isinstance(scope, list):
        raise SchemaError(f"Line {line}: rebac:lineage 'scope' must be a list")
    names = cast(list[object], scope)
    return LineageBinding(parent, path, tuple(str(name) for name in names))


def _parse_binding(kind: str, raw: str, line: int) -> Binding:
    if not raw:
        raise SchemaError(f"Line {line}: empty rebac:{kind} binding")

    if raw.startswith("{"):
        try:
            parsed: object = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"Line {line}: invalid JSON in rebac:{kind} binding: {exc}") from exc
        if not isinstance(parsed, dict):
            raise SchemaError(f"Line {line}: rebac:{kind} JSON binding must be an object")
        data = cast(dict[str, object], parsed)

        if kind == "field":
            path = data.get("path")
            if not isinstance(path, str) or not path:
                raise SchemaError(f"Line {line}: rebac:field JSON binding requires a non-empty 'path'")
            return FieldBinding(path=path, filters=_parse_filters(data.get("filters", {}), line, kind))

        if kind == "const":
            value = data.get("target_id") or data.get("value")
            if not isinstance(value, str) or not value:
                raise SchemaError(
                    f"Line {line}: rebac:const JSON binding requires a non-empty 'target_id' or 'value'"
                )
            return ConstBinding(value=value, filters=_parse_filters(data.get("filters", {}), line, kind))

        if kind == "lineage":
            return _parse_lineage(data, line)

        field = data.get("field")
        if not isinstance(field, str) or not field:
            raise SchemaError(f"Line {line}: rebac:attribute JSON binding requires a non-empty 'field'")
        raw_val = data.get("value")
        val = (
            None
            if raw_val is None or raw_val == ""
            else _coerce_scalar(raw_val, line, "rebac:attribute 'value'")
        )
        resource = data.get("resource", "")
        return AttributeBinding(
            field=field,
            value=val,
            resource="" if resource is None else str(resource),
            filters=_parse_filters(data.get("filters", {}), line, kind),
        )

    if kind == "lineage":
        raise SchemaError(f"Line {line}: rebac:lineage binding must be a JSON object")
    if kind == "field":
        return FieldBinding(path=raw)
    if kind == "const":
        return ConstBinding(value=raw)
    field, _, value = raw.partition("=")
    field = field.strip()
    if not field:
        raise SchemaError(f"Line {line}: rebac:attribute binding requires a non-empty field")
    return AttributeBinding(field=field, value=_parse_shorthand_scalar(value))


class _Parser:
    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._pos = 0

    def _peek(self) -> _Token:
        return self._tokens[self._pos]

    def _advance(self) -> _Token:
        tok = self._tokens[self._pos]
        self._pos += 1
        return tok

    def _expect(self, kind: str) -> _Token:
        tok = self._peek()
        if tok.kind != kind:
            raise SchemaError(f"Line {tok.line}: expected {kind}, got {tok.kind} ({tok.value!r})")
        return self._advance()

    def _parse_type_name(self) -> tuple[str, int]:
        first = self._expect("IDENT")
        parts = [first.value]
        last_line = first.line
        while self._peek().kind == "SLASH":
            self._advance()
            seg = self._expect("IDENT")
            parts.append(seg.value)
            last_line = seg.line
        return "/".join(parts), last_line

    def parse(self) -> Schema:
        definitions: dict[str, Definition] = {}
        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "BINDING":
                raise SchemaError(f"Line {tok.line}: misplaced rebac:{tok.value} binding outside relation")
            if tok.kind == "IDENT" and tok.value == "use":
                use_line = self._advance().line
                while self._peek().kind != "EOF" and self._peek().line == use_line:
                    self._advance()
                continue
            if tok.kind == "IDENT" and tok.value == "definition":
                defn = self._parse_definition()
                if defn.name in definitions:
                    raise SchemaError(f"Line {tok.line}: duplicate definition {defn.name!r}")
                definitions[defn.name] = defn
                continue
            raise SchemaError(f"Line {tok.line}: unexpected token {tok.value!r}")
        return Schema(definitions=definitions)

    def _parse_definition(self) -> Definition:
        self._advance()
        name, _ = self._parse_type_name()
        self._expect("LBRACE")

        relations: dict[str, Relation] = {}
        permissions: dict[str, Permission] = {}

        while self._peek().kind != "RBRACE":
            tok = self._peek()
            if tok.kind == "EOF":
                raise SchemaError(f"Line {tok.line}: unterminated definition {name!r}")
            if tok.kind == "BINDING":
                raise SchemaError(
                    f"Line {tok.line}: misplaced rebac:{tok.value} binding not attached to relation"
                )
            if tok.kind == "IDENT" and tok.value == "relation":
                rel = self._parse_relation(name)
                if rel.name in relations or rel.name in permissions:
                    raise SchemaError(f"Line {tok.line}: duplicate member {rel.name!r} in {name!r}")
                relations[rel.name] = rel
            elif tok.kind == "IDENT" and tok.value == "permission":
                perm = self._parse_permission()
                if perm.name in permissions or perm.name in relations:
                    raise SchemaError(f"Line {tok.line}: duplicate member {perm.name!r} in {name!r}")
                permissions[perm.name] = perm
            else:
                raise SchemaError(f"Line {tok.line}: expected 'relation' or 'permission', got {tok.value!r}")

        self._advance()
        return Definition(name=name, relations=relations, permissions=permissions)

    def _parse_relation(self, resource_type: str) -> Relation:
        self._advance()
        name = self._expect("IDENT").value
        self._expect("COLON")

        subjects: list[AllowedSubject] = []
        subject, last_line = self._parse_allowed_subject()
        subjects.append(subject)
        while self._peek().kind == "PIPE":
            self._advance()
            subject, last_line = self._parse_allowed_subject()
            subjects.append(subject)

        binding: Binding | None = None
        if self._peek().kind == "BINDING" and self._peek().line == last_line:
            btok = self._advance()
            binding = _parse_binding(btok.value, btok.extra, btok.line)
            if btok.value == "lineage" and any(s.subject_type != resource_type for s in subjects):
                raise SchemaError(f"Line {btok.line}: rebac:lineage relation must name its own type")

        return Relation(name=name, allowed_subjects=tuple(subjects), binding=binding)

    def _parse_allowed_subject(self) -> tuple[AllowedSubject, int]:
        subject_type, last_line = self._parse_type_name()
        subject_id = ""
        if self._peek().kind == "COLON":
            self._advance()
            if self._peek().kind == "STAR":
                star = self._advance()
                return AllowedSubject(subject_type=subject_type, wildcard=True), star.line
            ident = self._expect("IDENT")
            subject_id = ident.value
            last_line = ident.line
        if self._peek().kind == "HASH":
            self._advance()
            rel = self._expect("IDENT")
            return (
                AllowedSubject(subject_type=subject_type, relation=rel.value, subject_id=subject_id),
                rel.line,
            )
        return AllowedSubject(subject_type=subject_type, subject_id=subject_id), last_line

    def _parse_permission(self) -> Permission:
        self._advance()
        name = self._expect("IDENT").value
        self._expect("EQ")
        expr = self._parse_expr()
        return Permission(name=name, expr=expr)

    def _parse_expr(self) -> PermExpr:
        left = self._parse_intersect()
        while self._peek().kind in ("PLUS", "MINUS"):
            tok = self._advance()
            op: Literal["+", "-"] = "+" if tok.kind == "PLUS" else "-"
            left = PermBinOp(op=op, left=left, right=self._parse_intersect())
        return left

    def _parse_intersect(self) -> PermExpr:
        left = self._parse_atom()
        while self._peek().kind == "AMP":
            self._advance()
            left = PermBinOp(op="&", left=left, right=self._parse_atom())
        return left

    def _parse_atom(self) -> PermExpr:
        tok = self._peek()
        if tok.kind == "LPAREN":
            self._advance()
            expr = self._parse_expr()
            self._expect("RPAREN")
            return expr
        if tok.kind == "IDENT":
            self._advance()
            name = tok.value
            if name == "nil":
                return PermNil()
            if self._peek().kind == "ARROW":
                self._advance()
                perm = self._expect("IDENT").value
                return PermArrow(relation=name, permission=perm)
            return PermRef(name=name)
        raise SchemaError(f"Line {tok.line}: expected permission expression, got {tok.value!r}")


def parse_zed(text: str) -> Schema:
    """Parse a Zed schema string into a Schema AST."""
    return _Parser(_tokenize(text)).parse()
