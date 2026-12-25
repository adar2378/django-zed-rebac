from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import cache

from .filter_ir import (
    AllowAll,
    Fields,
    FilterIR,
    GenericParent,
    InField,
    Lineage,
    evaluate_ir,
    lineage_rows,
    read_fields,
)
from .frontier import ALL, EMPTY, Frontier, attribute_ir, row_filters_ir
from .schema import (
    AttributeBinding,
    ConstBinding,
    Definition,
    FieldBinding,
    LineageBinding,
    PermArrow,
    PermBinOp,
    PermExpr,
    PermNil,
    PermRef,
    Relation,
    Schema,
)
from .store import TupleStore
from .types import ObjectRef, RelationshipFilter, SubjectRef

type _Target = tuple[SubjectRef, Fields | None]
type _Step = tuple[ObjectRef, str]


def _deferred(record_fields: Callable[[ObjectRef], Fields | None], ref: ObjectRef) -> Fields:
    """Return a reader that loads ref's record once, on the first fact asked of it."""
    record = cache(record_fields)
    return lambda ir: read_fields(record(ref), ir)


class SubjectLookup:
    """Expand a permission on one object into the subjects of one type that hold it."""

    def __init__(
        self,
        schema: Schema,
        store: TupleStore,
        subject_type: str,
        *,
        max_depth: int,
        record_fields: Callable[[ObjectRef], Fields | None] | None,
        matching_subjects: Callable[[str, FilterIR], Iterable[str]] | None,
    ) -> None:
        """Bind the lookup to its schema, tuples, and row readers."""
        self._schema = schema
        self._store = store
        self._subject_type = subject_type
        self._max_depth = max_depth
        self._record_fields = record_fields
        self._matching_subjects = matching_subjects

    def holders(self, resource: ObjectRef, name: str, fields: Fields | None = None) -> Frontier:
        """Return the co-finite set of subject identifiers holding name on resource."""
        return self._holders(resource, name, fields, False, frozenset())

    def _holders(
        self, ref: ObjectRef, name: str, fields: Fields | None, negated: bool, visiting: frozenset[_Step]
    ) -> Frontier:
        defn = self._schema.get_definition(ref.object_type)
        if defn is None:
            return EMPTY
        step = (ref, name)
        if step in visiting or len(visiting) > self._max_depth:
            return ALL if negated else EMPTY
        if fields is None and self._record_fields is not None:
            fields = _deferred(self._record_fields, ref)
        visiting |= {step}
        if name in defn.permissions:
            return self._expand(ref, defn, defn.permissions[name].expr, fields, negated, visiting)
        if name in defn.relations:
            return self._members(ref, defn.relations[name], fields, negated, visiting)
        return EMPTY

    def _expand(
        self,
        ref: ObjectRef,
        defn: Definition,
        expr: PermExpr,
        fields: Fields | None,
        negated: bool,
        visiting: frozenset[_Step],
    ) -> Frontier:
        match expr:
            case PermNil():
                return EMPTY
            case PermRef(name="authenticated"):
                return ALL
            case PermRef(name=name):
                return self._holders(ref, name, fields, negated, visiting)
            case PermArrow(relation=relation, permission=permission):
                if (rel := defn.relations.get(relation)) is None:
                    return EMPTY
                targets = self._targets(ref, rel, fields, negated)
                if targets is None:
                    return ALL if negated else EMPTY
                found = EMPTY
                for target, facts in targets:
                    if not target.optional_relation:
                        parent = ObjectRef(target.subject_type, target.subject_id)
                        found = found.union(self._holders(parent, permission, facts, negated, visiting))
                return found
            case PermBinOp(op=op, left=left, right=right):
                held = self._expand(ref, defn, left, fields, negated, visiting)
                other = self._expand(ref, defn, right, fields, negated != (op == "-"), visiting)
                if op == "+":
                    return held.union(other)
                return held.intersect(other) if op == "&" else held.subtract(other)

    def _members(
        self,
        ref: ObjectRef,
        rel: Relation,
        fields: Fields | None,
        negated: bool,
        visiting: frozenset[_Step],
    ) -> Frontier:
        targets = self._targets(ref, rel, fields, negated)
        if targets is None:
            return ALL if negated else EMPTY
        found = EMPTY
        for subject, facts in targets:
            if subject.optional_relation:
                group = ObjectRef(subject.subject_type, subject.subject_id)
                found = found.union(
                    self._holders(group, subject.optional_relation, facts, negated, visiting)
                )
            elif subject.subject_type == self._subject_type:
                found = found.union(ALL if subject.is_wildcard else Frontier(frozenset({subject.subject_id})))
        return found

    def _targets(
        self, ref: ObjectRef, rel: Relation, fields: Fields | None, negated: bool
    ) -> list[_Target] | None:
        """Return the subjects a relation names on ref, or None when its facts are unknown."""
        match rel.binding:
            case None:
                return [
                    (row.subject, None)
                    for object_id in {ref.object_id, "*"}
                    for row in self._store.read(
                        RelationshipFilter(
                            object_type=ref.object_type, object_id=object_id, relation=rel.name
                        )
                    )
                ]
            case ConstBinding(value=value, filters=filters):
                if not evaluate_ir(row_filters_ir(filters), fields=fields, unknown=negated):
                    return []
                return self._named(rel, value)
            case FieldBinding(path=path, filters=filters):
                if not evaluate_ir(row_filters_ir(filters), fields=fields, unknown=negated):
                    return []
                types = {allowed.subject_type for allowed in rel.allowed_subjects}
                if rel.binding.generic or len(types) > 1:
                    targets: list[_Target] = []
                    for target_type in sorted(types):
                        facts = read_fields(fields, GenericParent(path, target_type, AllowAll()))
                        if f"{path}.__type__" not in facts:
                            return None
                        if facts[f"{path}.__type__"] == target_type:
                            targets += self._named(rel, facts.get(path), target_type)
                    return targets
                facts = read_fields(fields, InField(path, frozenset()))
                return self._named(rel, facts[path]) if path in facts else None
            case AttributeBinding(field=field, value=value, resource=resource) as binding:
                if resource:
                    if ref.object_id != resource:
                        return []
                    if self._matching_subjects is None:
                        return None
                    matching = self._matching_subjects(self._subject_type, attribute_ir(binding))
                    return (
                        [(SubjectRef(self._subject_type, subject_id), None) for subject_id in matching]
                        if any(allowed.subject_type == self._subject_type for allowed in rel.allowed_subjects)
                        else []
                    )
                if value is None and not binding.filters:
                    facts = read_fields(fields, InField(field, frozenset()))
                    return self._named(rel, facts[field]) if field in facts else None
                matched = evaluate_ir(attribute_ir(binding), fields=fields, unknown=negated)
                return self._named(rel, "*") if matched else []
            case LineageBinding(path=path, parent=parent, scope=scope):
                rows = lineage_rows(read_fields(fields, Lineage(path, parent, scope, AllowAll())), path)
                if rows is None:
                    return None
                return [(SubjectRef(ref.object_type, str(row_id)), facts) for row_id, facts in rows]

    @staticmethod
    def _named(rel: Relation, value: object, target_type: str = "") -> list[_Target]:
        """Return each allowed subject shape carrying one bound identifier."""
        return [
            (SubjectRef(allowed.subject_type, str(value), allowed.relation), None)
            for allowed in rel.allowed_subjects
            if value is not None
            and target_type in ("", allowed.subject_type)
            and allowed.subject_id in ("", str(value))
        ]
