# ReBAC Library Rules

Binding rules for all agents working in `/Users/saifulislam/Development/apexlabs/angee/rebac`.

## 1. Strict Layer Boundaries
- `rebac-core`: **Pure Python only.** Zero Django, zero SQL, zero GraphQL, zero HTTP, zero third-party runtime dependencies.
- `rebac-django` *(Phase 2)*: Thin Django + PostgreSQL adapter. Depends on `rebac-core` and Django. Zero GraphQL, zero Angee domain concepts.
- GraphQL / Strawberry integration does **not** belong in this repository. It lives in the consumer (`angee.graphql`).

## 2. Architecture Laws
- **Two-phase partial evaluation:** Resolve the actor's scope frontier from the tuple graph first; emit an abstract `FilterIR` (`AllowAll`, `AllowNone`, `InField`, `DirectIds`, `And`, `Or`, `Not`) for the adapter to push down as SQL.
- **Single identity graph:** All `user -> group -> role -> scope` edges live in `TupleStore`. Never traverse ORM M2M tables inside the graph resolver.
- **Explicit tiers, no silent fallback:** Every model permission compiles to an explicit `Tier` (`TIER_0`..`TIER_4`). Violations raise or fail checks rather than degrading silently.
- **Fail closed:** Missing actor raises `MissingActorError`. Unknown relations or permissions deny access.
- **Per-request memoization only:** `AuthContext` caches resolved frontiers for one operation/request and invalidates immediately on any tuple write. Never add cross-request caches.
- **Narrow internal elevation:** Prefer `allow_internal(resources, reason)` over blanket `system_context`.

## 3. Coding Style
- Python 3.12+ (`from __future__ import annotations`, `Protocol`, `StrEnum`, pattern matching).
- Concise, DRY, idiomatic Python. Never add code, flags, or parameters that serve no concrete purpose (e.g., only use `frozen=True` when hashability/immutability is actually needed, such as dict keys or set elements).
- No boilerplate wrappers, no speculative abstractions, no dead code.
- Simple, one-line docstrings on public classes and methods.
- No inline comments unless explaining a non-obvious invariant.
- No tests unless explicitly requested.
- Every change must pass `ruff check` and `pyright` (configured in `/Users/saifulislam/Development/apexlabs/angee/rebac/pyproject.toml` with `typeCheckingMode = "strict"` and `reportDeprecated = "error"`).
