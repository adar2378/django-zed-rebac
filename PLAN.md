# ReBAC Modular Split Plan

Local workspace for the clean two-layer ReBAC libraries designed for Angee.

## Layout
```text
/Users/saifulislam/Development/apexlabs/angee/rebac/
├── RULES.md
├── PLAN.md
└── packages/
    ├── rebac-core/        # Phase 1 (Pure Python, zero dependencies)
    └── rebac-django/      # Phase 2 (Thin Django + PostgreSQL adapter)
```

## Phase 1: `rebac-core` (Current)
Pure-Python authorization engine with zero framework imports:
1. `errors.py` — Typed error hierarchy (`RebacError`, `PermissionDenied`, `MissingActorError`, `SchemaError`, `TierViolationError`).
2. `types.py` — Value objects (`SubjectRef`, `ObjectRef`, `RelationshipTuple`, `RelationshipFilter`, `Actor`, `AnonymousActor`, `SystemActor`).
3. `context.py` — `contextvars`-backed execution state (`actor_context`, `system_context`, `allow_internal`, `current_actor`, `AuthContext` frontier cache with write invalidation).
4. `schema.py` — `.zed` AST, recursive-descent `parse_zed`, schema merging, and introspection (`find_permission`, `find_relation`, `field_gated_actions`, `subject_allowed_by_relation`).
5. `store.py` — `TupleStore` protocol and in-memory `MemoryTupleStore`.
6. `filter_ir.py` — Algebraic `FilterIR` AST (`AllowAll`, `AllowNone`, `InField`, `DirectIds`, `And`, `Or`, `Not`) with simplification.
7. `engine.py` — `Tier` classifier and `Evaluator` (`resolve_frontier`, `compile_filter`, `check`, `check_many`, `require`, `require_many`, `hidden_fields`).

## Phase 2: `rebac-django` (Next, after Core review)
Thin Django + PostgreSQL adapter:
- `PostgresTupleStore` over one `rebac_tuple` table with transaction invalidation hooks.
- `FilterIR -> Django Q` compiler (`company_id = ANY(%s::bigint[])`, `qs.none()`, no-op for `AllowAll`).
- `RebacQuerySet`, `RebacManager`, `RebacMixin`, `bounded_count(1001)`.
- `manage.py check` validators for declared Tiers and composite `(scope, sort)` indexes.
- Backward-compatible `rebac` re-export facade matching Angee's existing imports.
