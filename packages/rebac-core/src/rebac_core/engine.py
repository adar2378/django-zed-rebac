from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from itertools import count

from .context import AuthContext, current_actor, current_context, is_internal_allowed, is_sudo
from .errors import PermissionDenied, TierViolationError
from .filter_ir import (
    AllowAll,
    AllowNone,
    And,
    DirectIds,
    Fields,
    FilterIR,
    GenericParent,
    InField,
    Lineage,
    Not,
    Or,
    Scalar,
    combine_and,
    combine_or,
    evaluate_ir,
    negate,
)
from .frontier import ALL, EMPTY, Frontier, attribute_ir, row_filters_ir
from .lookup import SubjectLookup
from .schema import (
    AllowedSubject,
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
    field_gated_actions,
    subject_allowed_by_relation,
)
from .store import TupleStore
from .types import Actor, ObjectRef, RelationshipFilter, RelationshipTuple, SubjectRef, is_system_actor


class Tier(StrEnum):
    """Explicit evaluation complexity tier for a compiled permission."""

    TIER_0 = "tier_0"
    TIER_1 = "tier_1"
    TIER_2 = "tier_2"
    TIER_3 = "tier_3"
    TIER_4 = "tier_4"


_EVALUATOR_IDS = count(1)


def _actor_allowed_by_relation(rel: Relation, actor: SubjectRef) -> bool:
    if subject_allowed_by_relation(rel, actor):
        return True
    return not actor.optional_relation and any(
        s.subject_type == actor.subject_type and s.wildcard for s in rel.allowed_subjects
    )


def _pin_frontier(frontier: Frontier, subject_id: str) -> Frontier:
    if not subject_id:
        return frontier
    return frontier.intersect(Frontier(frozenset({subject_id})))


def _arrow_targets(rel: Relation) -> tuple[tuple[str, str], ...]:
    return tuple(dict.fromkeys((s.subject_type, s.subject_id) for s in rel.allowed_subjects))


def _filters_tier(filters: tuple[tuple[str, Scalar], ...]) -> Tier:
    if not filters:
        return Tier.TIER_0
    return Tier.TIER_3 if any("." in key for key, _ in filters) else Tier.TIER_1


def _lift_ir_through_field(ir: FilterIR, path: str) -> FilterIR:
    """Rewrite a filter on the record path names into one on its holder; an unset path matches nothing."""
    match ir:
        case AllowAll():
            return InField(f"{path}__isnull", frozenset({False}))
        case AllowNone():
            return AllowNone()
        case DirectIds(values=values):
            return InField(path, values) if values else AllowNone()
        case InField(field=field, values=values):
            return InField(f"{path}.{field}", values) if values else AllowNone()
        case GenericParent(field=inner_field, target_type=target_type, target_ir=target_ir):
            return GenericParent(f"{path}.{inner_field}", target_type, target_ir)
        case Lineage(path=inner_path, parent=parent, scope=scope, target_ir=target_ir):
            return Lineage(f"{path}.{inner_path}", parent, scope, target_ir)
        case And(items=items):
            return combine_and(*(_lift_ir_through_field(i, path) for i in items))
        case Or(items=items):
            return combine_or(*(_lift_ir_through_field(i, path) for i in items))
        case Not(item=inner):
            return combine_and(
                _lift_ir_through_field(AllowAll(), path), negate(_lift_ir_through_field(inner, path))
            )


def _classify_relation_ref(rel: Relation) -> Tier:
    match rel.binding:
        case ConstBinding(filters=filters):
            return _filters_tier(filters)
        case FieldBinding(path=path, filters=filters):
            base = Tier.TIER_3 if "." in path else Tier.TIER_1
            return max(base, _filters_tier(filters))
        case AttributeBinding(field=field, filters=filters):
            base = Tier.TIER_3 if "." in field else Tier.TIER_1
            return max(base, _filters_tier(filters))
        case LineageBinding():
            return Tier.TIER_3
        case None:
            return Tier.TIER_2


def _classify_target_perm(
    schema: Schema,
    target_type: str,
    target_perm: str,
    visiting: frozenset[tuple[str, str]],
    arrow_depth: int,
) -> Tier:
    target_defn = schema.get_definition(target_type)
    if target_defn is None or target_perm not in target_defn.permissions:
        return Tier.TIER_0
    key = (target_defn.name, target_perm)
    if key in visiting:
        return Tier.TIER_4
    return _classify_expr(
        schema,
        target_defn,
        target_defn.permissions[target_perm].expr,
        visiting | {key},
        arrow_depth,
    )


def _classify_arrow(
    schema: Schema,
    rel: Relation,
    target_perm: str,
    visiting: frozenset[tuple[str, str]],
    arrow_depth: int,
) -> Tier:
    target_types = list(dict.fromkeys(s.subject_type for s in rel.allowed_subjects))
    if rel.binding is not None:
        base = _classify_relation_ref(rel)
        bound_targets = (
            [rel.binding.resource]
            if isinstance(rel.binding, AttributeBinding) and rel.binding.resource
            else target_types
        )
        for target_type in bound_targets:
            if _classify_target_perm(schema, target_type, target_perm, visiting, arrow_depth) == Tier.TIER_4:
                return Tier.TIER_4
        return base

    if not target_types:
        return Tier.TIER_0
    if len(target_types) > 1 or arrow_depth >= 1:
        return Tier.TIER_4
    inner = _classify_target_perm(schema, target_types[0], target_perm, visiting, arrow_depth + 1)
    return Tier.TIER_4 if inner == Tier.TIER_4 else Tier.TIER_3


def _classify_expr(
    schema: Schema,
    defn: Definition,
    expr: PermExpr,
    visiting: frozenset[tuple[str, str]],
    arrow_depth: int,
) -> Tier:
    match expr:
        case PermNil():
            return Tier.TIER_0
        case PermRef(name=name):
            if name in defn.permissions:
                key = (defn.name, name)
                if key in visiting:
                    return Tier.TIER_0
                return _classify_expr(
                    schema,
                    defn,
                    defn.permissions[name].expr,
                    visiting | {key},
                    arrow_depth,
                )
            if name in defn.relations:
                return _classify_relation_ref(defn.relations[name])
            return Tier.TIER_0
        case PermArrow(relation=rel_name, permission=target_perm):
            rel = defn.relations.get(rel_name)
            if rel is None:
                return Tier.TIER_0
            return _classify_arrow(schema, rel, target_perm, visiting, arrow_depth)
        case PermBinOp(left=left, right=right):
            return max(
                _classify_expr(schema, defn, left, visiting, arrow_depth),
                _classify_expr(schema, defn, right, visiting, arrow_depth),
            )


def classify_tier(schema: Schema, resource_type: str, permission: str) -> Tier:
    """Classify the evaluation tier of a resource permission in the schema."""
    defn = schema.get_definition(resource_type)
    if defn is None:
        return Tier.TIER_0
    if permission in defn.permissions:
        return _classify_expr(
            schema,
            defn,
            defn.permissions[permission].expr,
            frozenset({(resource_type, permission)}),
            0,
        )
    if permission in defn.relations:
        return _classify_relation_ref(defn.relations[permission])
    return Tier.TIER_0


def _has_self_arrow(
    defn: Definition,
    expr: PermExpr,
    perm_name: str,
    visiting: frozenset[str] = frozenset(),
) -> bool:
    match expr:
        case PermRef(name=name):
            if name in visiting or name not in defn.permissions:
                return False
            return _has_self_arrow(defn, defn.permissions[name].expr, perm_name, visiting | {name})
        case PermArrow(relation=rel_name, permission=target_perm):
            rel = defn.relations.get(rel_name)
            if rel is None or rel.binding is not None or not any(
                s.subject_type == defn.name for s in rel.allowed_subjects
            ):
                return False
            if target_perm == perm_name:
                return True
            if target_perm in visiting or target_perm not in defn.permissions:
                return False
            return _has_self_arrow(
                defn, defn.permissions[target_perm].expr, perm_name, visiting | {target_perm}
            )
        case PermBinOp(left=left, right=right):
            return _has_self_arrow(defn, left, perm_name, visiting) or _has_self_arrow(
                defn, right, perm_name, visiting
            )
        case _:
            return False


class Evaluator:
    """Two-phase ReBAC evaluator compiling tuple frontiers into FilterIR."""

    def __init__(
        self,
        schema: Schema,
        store: TupleStore,
        *,
        max_depth: int = 16,
        subject_attributes: Callable[[SubjectRef], Fields | None] | None = None,
        record_fields: Callable[[ObjectRef], Fields | None] | None = None,
        matching_subjects: Callable[[str, FilterIR], Iterable[str]] | None = None,
    ) -> None:
        """Initialize with a schema, a tuple store, and optional readers of subject and record rows."""
        self.schema = schema
        self.store = store
        self.max_depth = max_depth
        self._subject_attributes = subject_attributes
        self._record_fields = record_fields
        self._matching_subjects = matching_subjects
        self._id = next(_EVALUATOR_IDS)

    def _get_cache(self, ctx: AuthContext | None, actor: Actor) -> dict[tuple[str, str], object] | None:
        if ctx is None or ctx.actor != actor:
            return None
        gen = self.store.generation
        if ctx.generations.get(self._id) != gen:
            ctx.frontiers[self._id] = {}
            ctx.generations[self._id] = gen
        return ctx.frontiers.setdefault(self._id, {})

    def write(self, tuples: Iterable[RelationshipTuple]) -> int:
        """Validate and write tuples to the store, invalidating cached frontiers."""
        batch = list(tuples)
        for t in batch:
            defn = self.schema.get_definition(t.resource.object_type)
            if defn is None or t.relation not in defn.relations:
                raise ValueError(
                    f"Unknown relation {t.resource.object_type}#{t.relation} in schema"
                )
            rel = defn.relations[t.relation]
            if not _actor_allowed_by_relation(rel, t.subject):
                raise ValueError(
                    f"Subject {t.subject} is not allowed on {t.resource.object_type}#{t.relation}"
                )
        count = self.store.write(batch)
        if (ctx := current_context()) is not None:
            ctx.invalidate()
        return count

    def delete(self, filter: RelationshipFilter) -> int:
        """Delete matching tuples from the store and invalidate cached frontiers."""
        count = self.store.delete(filter)
        if (ctx := current_context()) is not None:
            ctx.invalidate()
        return count

    def resolve_frontier(
        self,
        actor: Actor,
        object_type: str,
        relation_or_permission: str,
        *,
        ctx: AuthContext | None = None,
    ) -> Frontier:
        """Resolve the co-finite Frontier of object IDs where actor holds relation_or_permission."""
        if is_system_actor(actor):
            return ALL
        if not isinstance(actor, SubjectRef):
            return EMPTY
        cache = self._get_cache(ctx, actor)
        frontier, _ = self._resolve(actor, object_type, relation_or_permission, cache, frozenset(), 0)
        return frontier

    def _resolve_internal(
        self,
        actor: SubjectRef,
        object_type: str,
        name: str,
        ctx: AuthContext | None,
    ) -> tuple[Frontier, bool]:
        cache = self._get_cache(ctx, actor)
        return self._resolve(actor, object_type, name, cache, frozenset(), 0)

    def _resolve(
        self,
        actor: SubjectRef,
        object_type: str,
        name: str,
        cache: dict[tuple[str, str], object] | None,
        visiting: frozenset[tuple[str, str]],
        depth: int,
        overrides: Mapping[tuple[str, str], Frontier] | None = None,
    ) -> tuple[Frontier, bool]:
        key = (object_type, name)
        if overrides is not None and key in overrides:
            return overrides[key], False
        if cache is not None and overrides is None and key in cache:
            cached = cache[key]
            if isinstance(cached, Frontier):
                return cached, False
        if depth > self.max_depth or key in visiting:
            return EMPTY, True

        defn = self.schema.get_definition(object_type)
        if defn is None:
            return EMPTY, False

        next_visiting = visiting | {key}
        if name in defn.permissions:
            perm_expr = defn.permissions[name].expr
            if overrides is None and _has_self_arrow(defn, perm_expr, name):
                result, cyclic = self._resolve_fixed_point(actor, defn, name, perm_expr, cache, depth)
            else:
                result, cyclic = self._resolve_expr(
                    actor, defn, perm_expr, cache, next_visiting, depth + 1, overrides
                )
        elif name in defn.relations:
            result, cyclic = self._resolve_relation(
                actor, object_type, defn.relations[name], cache, next_visiting, depth + 1, overrides
            )
        else:
            return EMPTY, False

        if cache is not None and overrides is None and not cyclic:
            cache[key] = result
        return result, cyclic

    def _resolve_fixed_point(
        self,
        actor: SubjectRef,
        defn: Definition,
        perm_name: str,
        expr: PermExpr,
        cache: dict[tuple[str, str], object] | None,
        depth: int,
    ) -> tuple[Frontier, bool]:
        key = (defn.name, perm_name)
        current = EMPTY
        cyclic = False
        for _ in range(self.max_depth + 1):
            next_val, step_cyclic = self._resolve_expr(
                actor, defn, expr, cache, frozenset(), depth + 1, {key: current}
            )
            cyclic = cyclic or step_cyclic
            if next_val == current:
                return current, cyclic
            current = next_val
        return current, True

    def _resolve_expr(
        self,
        actor: SubjectRef,
        defn: Definition,
        expr: PermExpr,
        cache: dict[tuple[str, str], object] | None,
        visiting: frozenset[tuple[str, str]],
        depth: int,
        overrides: Mapping[tuple[str, str], Frontier] | None = None,
    ) -> tuple[Frontier, bool]:
        match expr:
            case PermNil():
                return EMPTY, False
            case PermRef(name=name):
                if name == "authenticated":
                    return ALL, False
                return self._resolve(actor, defn.name, name, cache, visiting, depth, overrides)
            case PermArrow(relation=rel_name, permission=target_perm):
                rel = defn.relations.get(rel_name)
                if rel is None:
                    return EMPTY, False
                return self._resolve_arrow(
                    actor, defn.name, rel, target_perm, cache, visiting, depth, overrides
                )
            case PermBinOp(op=op, left=left, right=right):
                left_val, left_cyc = self._resolve_expr(
                    actor, defn, left, cache, visiting, depth, overrides
                )
                if op == "+" and left_val.is_all:
                    return ALL, left_cyc
                if op in ("&", "-") and left_val.is_empty:
                    return EMPTY, left_cyc
                right_val, right_cyc = self._resolve_expr(
                    actor, defn, right, cache, visiting, depth, overrides
                )
                combined_cyc = left_cyc or right_cyc
                if op == "+":
                    return left_val.union(right_val), combined_cyc
                if op == "&":
                    return left_val.intersect(right_val), combined_cyc
                if right_cyc:
                    return EMPTY, True
                return left_val.subtract(right_val), combined_cyc

    def _collect_resources(self, filt: RelationshipFilter, found: set[str]) -> bool:
        for t in self.store.read(filt):
            if t.resource.object_id == "*":
                return True
            found.add(t.resource.object_id)
        return False

    def _collect_for_subjects(
        self,
        object_type: str,
        relation: str,
        subject_type: str,
        subject_relation: str,
        frontier: Frontier,
        found: set[str],
    ) -> bool:
        if frontier.is_empty:
            return False
        if frontier.negated:
            for t in self.store.read(
                RelationshipFilter(
                    object_type=object_type,
                    relation=relation,
                    subject_type=subject_type,
                    subject_relation=subject_relation,
                )
            ):
                if t.subject.subject_id in frontier.ids:
                    continue
                if t.resource.object_id == "*":
                    return True
                found.add(t.resource.object_id)
            return False
        return self._collect_resources(
            RelationshipFilter(
                object_type=object_type,
                relation=relation,
                subject_type=subject_type,
                subject_ids=frontier.ids,
                subject_relation=subject_relation,
            ),
            found,
        )

    def _resolve_arrow(
        self,
        actor: SubjectRef,
        object_type: str,
        rel: Relation,
        target_perm: str,
        cache: dict[tuple[str, str], object] | None,
        visiting: frozenset[tuple[str, str]],
        depth: int,
        overrides: Mapping[tuple[str, str], Frontier] | None = None,
    ) -> tuple[Frontier, bool]:
        targets = _arrow_targets(rel)
        if isinstance(rel.binding, ConstBinding):
            if rel.binding.filters:
                return EMPTY, True
            cyclic = False
            for target_type, pinned_id in targets:
                if pinned_id and pinned_id != rel.binding.value:
                    continue
                target_val, c = self._resolve(
                    actor, target_type, target_perm, cache, visiting, depth, overrides
                )
                cyclic = cyclic or c
                if target_val.contains(rel.binding.value):
                    return ALL, cyclic
            return EMPTY, cyclic

        if isinstance(rel.binding, AttributeBinding) and rel.binding.resource:
            if not _actor_allowed_by_relation(rel, actor):
                return EMPTY, False
            if self._subject_attributes is None:
                return EMPTY, True
            attrs = self._subject_attributes(actor)
            if attrs is None:
                return EMPTY, False
            if evaluate_ir(attribute_ir(rel.binding), fields=attrs):
                return Frontier(frozenset({rel.binding.resource})), False
            return EMPTY, False

        if rel.binding is not None:
            return EMPTY, True

        found: set[str] = set()
        cyclic = False
        for target_type, pinned_id in targets:
            target_val, c = self._resolve(
                actor, target_type, target_perm, cache, visiting, depth, overrides
            )
            cyclic = cyclic or c
            target_val = _pin_frontier(target_val, pinned_id)
            if self._collect_for_subjects(object_type, rel.name, target_type, "", target_val, found):
                return ALL, cyclic
        return Frontier(frozenset(found)), cyclic

    def _resolve_relation(
        self,
        actor: SubjectRef,
        object_type: str,
        rel: Relation,
        cache: dict[tuple[str, str], object] | None,
        visiting: frozenset[tuple[str, str]],
        depth: int,
        overrides: Mapping[tuple[str, str], Frontier] | None = None,
    ) -> tuple[Frontier, bool]:
        if isinstance(rel.binding, ConstBinding):
            if subject_allowed_by_relation(rel, actor) and actor.subject_id == rel.binding.value:
                return (ALL, False) if not rel.binding.filters else (EMPTY, True)
            return EMPTY, False

        if isinstance(rel.binding, AttributeBinding) and rel.binding.resource:
            if not _actor_allowed_by_relation(rel, actor):
                return EMPTY, False
            if self._subject_attributes is None:
                return EMPTY, True
            attrs = self._subject_attributes(actor)
            if attrs is None:
                return EMPTY, False
            if evaluate_ir(attribute_ir(rel.binding), fields=attrs):
                return Frontier(frozenset({rel.binding.resource})), False
            return EMPTY, False

        if rel.binding is not None:
            return EMPTY, True

        found: set[str] = set()
        cyclic = False
        self_usersets: list[AllowedSubject] = []

        if subject_allowed_by_relation(rel, actor) and self._collect_resources(
            RelationshipFilter(
                object_type=object_type,
                relation=rel.name,
                subject_type=actor.subject_type,
                subject_id=actor.subject_id,
                subject_relation=actor.optional_relation,
            ),
            found,
        ):
            return ALL, False

        if (
            not actor.optional_relation
            and any(s.subject_type == actor.subject_type and s.wildcard for s in rel.allowed_subjects)
            and self._collect_resources(
                RelationshipFilter(
                    object_type=object_type,
                    relation=rel.name,
                    subject_type=actor.subject_type,
                    subject_id="*",
                    subject_relation="",
                ),
                found,
            )
        ):
            return ALL, False

        for allowed in rel.allowed_subjects:
            if not allowed.relation:
                continue
            if allowed.subject_type == object_type and allowed.relation == rel.name:
                self_usersets.append(allowed)
                continue
            subject_val, c = self._resolve(
                actor, allowed.subject_type, allowed.relation, cache, visiting, depth, overrides
            )
            cyclic = cyclic or c
            subject_val = _pin_frontier(subject_val, allowed.subject_id)
            if self._collect_for_subjects(
                object_type, rel.name, allowed.subject_type, allowed.relation, subject_val, found
            ):
                return ALL, cyclic

        if self_usersets and found:
            pinned_self = frozenset(a.subject_id for a in self_usersets if a.subject_id)
            unpinned_self = any(not a.subject_id for a in self_usersets)
            frontier = set(found) if unpinned_self else (found & pinned_self)
            steps = depth
            while frontier and steps <= self.max_depth:
                next_frontier: set[str] = set()
                for t in self.store.read(
                    RelationshipFilter(
                        object_type=object_type,
                        relation=rel.name,
                        subject_type=object_type,
                        subject_ids=frozenset(frontier),
                        subject_relation=rel.name,
                    )
                ):
                    if t.resource.object_id == "*":
                        return ALL, cyclic
                    if t.resource.object_id not in found:
                        found.add(t.resource.object_id)
                        if unpinned_self or t.resource.object_id in pinned_self:
                            next_frontier.add(t.resource.object_id)
                frontier = next_frontier
                steps += 1
            if frontier:
                cyclic = True

        return Frontier(frozenset(found)), cyclic

    def compile_filter(
        self,
        resource_type: str,
        permission: str,
        *,
        actor: Actor | None = None,
        max_tier: Tier | None = None,
    ) -> FilterIR:
        """Compile a resource permission for an actor into a simplified FilterIR."""
        resolved_actor = current_actor() if actor is None else actor
        if is_system_actor(resolved_actor):
            return AllowAll()
        if actor is None and (is_sudo() or is_internal_allowed(resource_type)):
            return AllowAll()
        if max_tier is not None:
            tier = classify_tier(self.schema, resource_type, permission)
            if tier > max_tier:
                raise TierViolationError(
                    f"{resource_type}.{permission} is {tier.value}, exceeds max_tier {max_tier.value}"
                )
        if not isinstance(resolved_actor, SubjectRef):
            return AllowNone()

        return self._compile_target(resolved_actor, resource_type, permission, current_context(), -1, False)

    def _compile_expr(
        self,
        actor: SubjectRef,
        defn: Definition,
        expr: PermExpr,
        ctx: AuthContext | None,
        visiting: frozenset[tuple[str, str]],
        depth: int,
        negated: bool = False,
    ) -> FilterIR:
        if depth > self.max_depth:
            return AllowAll() if negated else AllowNone()
        match expr:
            case PermNil():
                return AllowNone()
            case PermRef(name=name):
                if name == "authenticated":
                    return AllowAll()
                if name in defn.permissions:
                    key = (defn.name, name)
                    if key in visiting:
                        return AllowAll() if negated else AllowNone()
                    return self._compile_expr(
                        actor,
                        defn,
                        defn.permissions[name].expr,
                        ctx,
                        visiting | {key},
                        depth + 1,
                        negated,
                    )
                if name in defn.relations:
                    return self._compile_relation_ref(actor, defn, defn.relations[name], ctx, negated)
                return AllowNone()
            case PermArrow(relation=rel_name, permission=target_perm):
                rel = defn.relations.get(rel_name)
                if rel is None:
                    return AllowNone()
                return self._compile_arrow(actor, defn, rel, target_perm, ctx, depth, negated)
            case PermBinOp(op=op, left=left, right=right):
                left_ir = self._compile_expr(actor, defn, left, ctx, visiting, depth, negated)
                if op == "+" and isinstance(left_ir, AllowAll):
                    return AllowAll()
                if op in ("&", "-") and isinstance(left_ir, AllowNone):
                    return AllowNone()
                right_negated = (not negated) if op == "-" else negated
                right_ir = self._compile_expr(actor, defn, right, ctx, visiting, depth, right_negated)
                if op == "+":
                    return combine_or(left_ir, right_ir)
                if op == "&":
                    return combine_and(left_ir, right_ir)
                return combine_and(left_ir, negate(right_ir))

    def _compile_relation_ref(
        self,
        actor: SubjectRef,
        defn: Definition,
        rel: Relation,
        ctx: AuthContext | None,
        negated: bool = False,
    ) -> FilterIR:
        match rel.binding:
            case ConstBinding(value=value, filters=filters):
                if not (subject_allowed_by_relation(rel, actor) and actor.subject_id == value):
                    return AllowNone()
                return row_filters_ir(filters)
            case FieldBinding(path=path, filters=filters, generic=generic):
                by_type: dict[str, Frontier] = {}
                if subject_allowed_by_relation(rel, actor):
                    by_type[actor.subject_type] = Frontier(frozenset({actor.subject_id}))
                cyclic = False
                for allowed in rel.allowed_subjects:
                    if allowed.relation:
                        sub, c = self._resolve_internal(actor, allowed.subject_type, allowed.relation, ctx)
                        cyclic = cyclic or c
                        by_type[allowed.subject_type] = by_type.get(allowed.subject_type, EMPTY).union(
                            _pin_frontier(sub, allowed.subject_id)
                        )
                if negated and cyclic:
                    return AllowAll()
                polymorphic = generic or len({s.subject_type for s in rel.allowed_subjects}) > 1
                matched = combine_or(
                    *(
                        GenericParent(path, target_type, frontier.to_direct_ir())
                        if polymorphic
                        else _lift_ir_through_field(frontier.to_direct_ir(), path)
                        for target_type, frontier in by_type.items()
                        if not frontier.is_empty
                    )
                )
                return combine_and(matched, row_filters_ir(filters))
            case AttributeBinding() as binding:
                if not _actor_allowed_by_relation(rel, actor):
                    return AllowNone()
                if binding.value is None and not binding.filters:
                    return InField(binding.field, frozenset({actor.subject_id}))
                return attribute_ir(binding)
            case LineageBinding(parent=parent, path=path, scope=scope):
                if not subject_allowed_by_relation(rel, actor):
                    return AllowNone()
                return Lineage(path, parent, scope, DirectIds(frozenset({actor.subject_id})))
            case None:
                frontier, cyclic = self._resolve_internal(actor, defn.name, rel.name, ctx)
                if negated and cyclic:
                    return AllowAll()
                return frontier.to_direct_ir()

    def _compile_target(
        self,
        actor: SubjectRef,
        target_type: str,
        name: str,
        ctx: AuthContext | None,
        depth: int,
        negated: bool,
    ) -> FilterIR:
        defn = self.schema.get_definition(target_type)
        if defn is None:
            return AllowNone()
        if name in defn.permissions:
            visiting = frozenset({(target_type, name)})
            expr = defn.permissions[name].expr
            return self._compile_expr(actor, defn, expr, ctx, visiting, depth + 1, negated)
        if name in defn.relations:
            return self._compile_relation_ref(actor, defn, defn.relations[name], ctx, negated)
        return AllowNone()

    def _compile_arrow(
        self,
        actor: SubjectRef,
        defn: Definition,
        rel: Relation,
        target_perm: str,
        ctx: AuthContext | None,
        depth: int,
        negated: bool = False,
    ) -> FilterIR:
        targets = _arrow_targets(rel)
        match rel.binding:
            case ConstBinding(value=value, filters=filters):
                cyclic = False
                for target_type, pinned_id in targets:
                    if pinned_id and pinned_id != value:
                        continue
                    sub, c = self._resolve_internal(actor, target_type, target_perm, ctx)
                    cyclic = cyclic or c
                    if sub.contains(value):
                        return row_filters_ir(filters)
                return AllowAll() if negated and cyclic else AllowNone()
            case FieldBinding(path=path, filters=filters, generic=generic):
                polymorphic = generic or len({target_type for target_type, _ in targets}) > 1
                branches: list[FilterIR] = []
                for target_type, pinned_id in targets:
                    target_ir = self._compile_target(actor, target_type, target_perm, ctx, depth, negated)
                    if pinned_id:
                        target_ir = combine_and(target_ir, DirectIds(frozenset({pinned_id})))
                    if isinstance(target_ir, AllowNone):
                        continue
                    branches.append(
                        GenericParent(path, target_type, target_ir)
                        if polymorphic
                        else _lift_ir_through_field(target_ir, path)
                    )
                return combine_and(combine_or(*branches), row_filters_ir(filters))
            case LineageBinding(parent=parent, path=path, scope=scope):
                target_ir = self._compile_target(actor, defn.name, target_perm, ctx, depth, negated)
                if isinstance(target_ir, (AllowAll, AllowNone)):
                    return target_ir
                return Lineage(path, parent, scope, target_ir)
            case AttributeBinding(field=field, value=value, resource=resource) as binding:
                target_pairs = ((resource, ""),) if resource else targets
                frontier = EMPTY
                cyclic = False
                for target_type, pinned_id in target_pairs:
                    sub, c = self._resolve_internal(actor, target_type, target_perm, ctx)
                    cyclic = cyclic or c
                    frontier = frontier.union(_pin_frontier(sub, pinned_id))
                if negated and cyclic:
                    return AllowAll()
                if value is not None:
                    return attribute_ir(binding) if frontier.contains(str(value)) else AllowNone()
                extra = row_filters_ir(binding.filters)
                return combine_and(_lift_ir_through_field(frontier.to_direct_ir(), field), extra)
            case None:
                cache = self._get_cache(ctx, actor)
                frontier, cyclic = self._resolve_arrow(
                    actor, defn.name, rel, target_perm, cache, frozenset(), 0
                )
                if negated and cyclic:
                    return AllowAll()
                return frontier.to_direct_ir()

    def _deny(self, resource_type: str, permission: str, resource_id: str | None) -> PermissionDenied:
        target = f"{resource_type}:{resource_id}" if resource_id is not None else resource_type
        return PermissionDenied(permission=permission, resource=target)

    def check(
        self,
        resource_type: str,
        permission: str,
        *,
        resource_id: str | None = None,
        fields: Fields | None = None,
        actor: Actor | None = None,
    ) -> bool:
        """Return whether the actor holds permission on the given record."""
        ir = self.compile_filter(resource_type, permission, actor=actor)
        return evaluate_ir(ir, resource_id=resource_id, fields=fields)

    def check_many(
        self,
        resource_type: str,
        permission: str,
        items: Iterable[tuple[str | None, Fields]],
        *,
        actor: Actor | None = None,
    ) -> list[bool]:
        """Return per-record authorization decisions for a batch of records."""
        ir = self.compile_filter(resource_type, permission, actor=actor)
        return [evaluate_ir(ir, resource_id=rid, fields=flds) for rid, flds in items]

    def require(
        self,
        resource_type: str,
        permission: str,
        *,
        resource_id: str | None = None,
        fields: Fields | None = None,
        actor: Actor | None = None,
    ) -> None:
        """Raise PermissionDenied if the actor lacks permission on the record."""
        if not self.check(resource_type, permission, resource_id=resource_id, fields=fields, actor=actor):
            raise self._deny(resource_type, permission, resource_id)

    def require_many(
        self,
        resource_type: str,
        permission: str,
        items: Iterable[tuple[str | None, Fields]],
        *,
        actor: Actor | None = None,
    ) -> None:
        """Raise PermissionDenied if any record in the batch is unauthorized."""
        ir = self.compile_filter(resource_type, permission, actor=actor)
        for resource_id, fields in items:
            if not evaluate_ir(ir, resource_id=resource_id, fields=fields):
                raise self._deny(resource_type, permission, resource_id)

    def hidden_fields(
        self,
        resource_type: str,
        *,
        resource_id: str | None = None,
        fields: Fields | None = None,
        actor: Actor | None = None,
        prefix: str = "read__",
    ) -> frozenset[str]:
        """Return field names denied by prefixed field-gated permissions."""
        gated = field_gated_actions(self.schema, resource_type, prefix=prefix)
        return frozenset(
            field_name
            for field_name, perm_name in gated.items()
            if not self.check(
                resource_type,
                perm_name,
                resource_id=resource_id,
                fields=fields,
                actor=actor,
            )
        )

    def lookup_subjects(
        self, resource: ObjectRef, permission: str, subject_type: str, *, fields: Fields | None = None
    ) -> list[SubjectRef]:
        """Return the subjects of one type holding permission on resource; `*` means an open-ended set."""
        lookup = SubjectLookup(
            self.schema,
            self.store,
            subject_type,
            max_depth=self.max_depth,
            record_fields=self._record_fields,
            matching_subjects=self._matching_subjects,
        )
        holders = lookup.holders(resource, permission, fields)
        if holders.negated:
            return [SubjectRef(subject_type, "*")]
        return [SubjectRef(subject_type, subject_id) for subject_id in sorted(holders.ids)]
