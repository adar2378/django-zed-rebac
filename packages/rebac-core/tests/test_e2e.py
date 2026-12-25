from __future__ import annotations

from collections.abc import Iterable, Sequence

import pytest
from rebac_core import (
    ANONYMOUS,
    AllowAll,
    AllowNone,
    DirectIds,
    Evaluator,
    Frontier,
    InField,
    MemoryTupleStore,
    MissingActorError,
    Not,
    ObjectRef,
    PermissionDenied,
    RelationshipFilter,
    RelationshipTuple,
    SchemaError,
    SubjectRef,
    Tier,
    TierViolationError,
    actor_context,
    allow_internal,
    classify_tier,
    merge_schemas,
    parse_zed,
    system_context,
)

BASE_ZED = """
use typechecking

definition auth/user {}

definition angee/role {
    relation member: auth/user | auth/group#member
    permission holder = member
}

definition auth/group {
    relation member: auth/user | auth/group#member
}

definition arp/workspace {
    relation member: auth/user | auth/group#member
}

definition arp/company {
    relation workspace: arp/workspace
    relation company_member: auth/user | auth/group#member
    relation accounting_user: auth/user | auth/group#member
    relation hr_admin: auth/user | auth/group#member
    relation blocked: auth/user

    permission member = (company_member + accounting_user + hr_admin) & workspace->member - blocked
    permission ledger_editor = accounting_user & workspace->member - blocked
}
"""

ACCOUNTING_ZED = """
definition accounting/bill {
    relation admin: angee/role // rebac:const=admin
    relation company: arp/company // rebac:field=company_id

    permission read = company->member + admin->holder
    permission write = company->ledger_editor + admin->holder
}

definition accounting/number_series {
    relation admin: angee/role // rebac:const=admin
    permission write = admin->holder
}

definition accounting/order_line {
    relation company: arp/company // rebac:field={"path": "order.company_id"}
    permission read = company->member
}

definition messaging/message {
    relation parent: accounting/bill | arp/company
    permission read = parent->read
}
"""

HR_ZED = """
definition hr/employee {
    relation admin: angee/role // rebac:const=admin
    relation company: arp/company // rebac:field=company_id
    relation public_viewer: auth/user:*

    permission read = company->member + public_viewer + admin->holder
    permission read__hourly_cost = company->hr_admin + admin->holder
}
"""

ACCOUNTING_EXT_ZED = """
definition accounting/bill {
    permission match = write
}
"""


class CountingStore(MemoryTupleStore):
    """MemoryTupleStore that counts read calls to verify frontier memoization."""

    def __init__(self, tuples: Iterable[RelationshipTuple] = ()) -> None:
        super().__init__(tuples)
        self.reads = 0

    def read(self, filter: RelationshipFilter) -> Sequence[RelationshipTuple]:
        self.reads += 1
        return super().read(filter)


def _build_erp() -> tuple[Evaluator, CountingStore]:
    schema = merge_schemas(
        parse_zed(src) for src in (BASE_ZED, ACCOUNTING_ZED, HR_ZED, ACCOUNTING_EXT_ZED)
    )
    mia = SubjectRef.of("auth/user", "mia")
    ana = SubjectRef.of("auth/user", "ana")
    nora = SubjectRef.of("auth/user", "nora")
    tom = SubjectRef.of("auth/user", "tom")
    leo = SubjectRef.of("auth/user", "leo")
    admin = SubjectRef.of("auth/user", "root")

    tuples = [
        RelationshipTuple(ObjectRef.of("angee/role", "admin"), "member", admin),
        RelationshipTuple(ObjectRef.of("auth/group", "sub_acct"), "member", ana),
        RelationshipTuple(
            ObjectRef.of("auth/group", "accounting"),
            "member",
            SubjectRef.of("auth/group", "sub_acct", "member"),
        ),
        RelationshipTuple(ObjectRef.of("auth/group", "accounting"), "member", leo),
        RelationshipTuple(ObjectRef.of("arp/workspace", "ws1"), "member", mia),
        RelationshipTuple(
            ObjectRef.of("arp/workspace", "ws1"),
            "member",
            SubjectRef.of("auth/group", "accounting", "member"),
        ),
        RelationshipTuple(ObjectRef.of("arp/workspace", "ws1"), "member", nora),
        RelationshipTuple(ObjectRef.of("arp/workspace", "ws1"), "member", tom),
        RelationshipTuple(ObjectRef.of("arp/company", "north"), "workspace", SubjectRef.of("arp/workspace", "ws1")),
        RelationshipTuple(ObjectRef.of("arp/company", "west"), "workspace", SubjectRef.of("arp/workspace", "ws1")),
        RelationshipTuple(ObjectRef.of("arp/company", "south"), "workspace", SubjectRef.of("arp/workspace", "ws1")),
        RelationshipTuple(ObjectRef.of("arp/company", "north"), "company_member", mia),
        RelationshipTuple(ObjectRef.of("arp/company", "west"), "company_member", mia),
        RelationshipTuple(
            ObjectRef.of("arp/company", "north"),
            "accounting_user",
            SubjectRef.of("auth/group", "accounting", "member"),
        ),
        RelationshipTuple(ObjectRef.of("arp/company", "north"), "blocked", leo),
        RelationshipTuple(ObjectRef.of("arp/company", "north"), "hr_admin", nora),
        RelationshipTuple(ObjectRef.of("arp/company", "south"), "company_member", tom),
    ]
    store = CountingStore(tuples)
    return Evaluator(schema, store), store


def test_parse_and_merge_rejects_invalid_zed() -> None:
    with pytest.raises(SchemaError):
        parse_zed("definition bad { permission read = }")

    ev, _ = _build_erp()
    bill = ev.schema.get_definition("accounting/bill")
    assert bill is not None
    assert {"read", "write", "match"} <= set(bill.permissions)


def test_e2e_roles_nested_groups_intersection_and_exclusion() -> None:
    ev, _ = _build_erp()

    with actor_context(SubjectRef.of("auth/user", "mia")):
        assert ev.compile_filter("accounting/bill", "read") == InField("company_id", frozenset({"north", "west"}))
        assert ev.compile_filter("accounting/bill", "write") == AllowNone()
        assert ev.check("accounting/bill", "read", fields={"company_id": "north"}) is True
        assert ev.check("accounting/bill", "read", fields={"company_id": "south"}) is False
        with pytest.raises(PermissionDenied):
            ev.require("accounting/bill", "match", resource_id="12", fields={"company_id": "north"})

    with actor_context(SubjectRef.of("auth/user", "ana")):
        assert ev.compile_filter("accounting/bill", "match") == InField("company_id", frozenset({"north"}))
        ev.require_many(
            "accounting/bill",
            "match",
            [("1", {"company_id": "north"}), ("2", {"company_id": "north"})],
        )
        with pytest.raises(PermissionDenied):
            ev.require_many(
                "accounting/bill",
                "match",
                [("1", {"company_id": "north"}), ("2", {"company_id": "south"})],
            )

    # Leo is in Accounting at North, but explicitly excluded via `- blocked`.
    with actor_context(SubjectRef.of("auth/user", "leo")):
        assert ev.compile_filter("accounting/bill", "read") == AllowNone()
        assert ev.compile_filter("accounting/bill", "write") == AllowNone()

    # Global admin short-circuits to AllowAll via `rebac:const=admin`.
    with actor_context(SubjectRef.of("auth/user", "root")):
        assert ev.compile_filter("accounting/bill", "write") == AllowAll()


def test_field_visibility_and_frontier_memoization() -> None:
    ev, store = _build_erp()

    with actor_context(SubjectRef.of("auth/user", "mia")):
        assert ev.hidden_fields("hr/employee", fields={"company_id": "north"}) == frozenset({"hourly_cost"})
        reads_after_first = store.reads
        assert ev.hidden_fields("hr/employee", fields={"company_id": "west"}) == frozenset({"hourly_cost"})
        assert store.reads == reads_after_first

    with actor_context(SubjectRef.of("auth/user", "nora")):
        assert ev.hidden_fields("hr/employee", fields={"company_id": "north"}) == frozenset()

    # Revoking Nora's hr_admin tuple invalidates the active context immediately.
    with actor_context(SubjectRef.of("auth/user", "nora")):
        assert ev.hidden_fields("hr/employee", fields={"company_id": "north"}) == frozenset()
        ev.delete(
            RelationshipFilter(
                object_type="arp/company",
                object_id="north",
                relation="hr_admin",
                subject_id="nora",
            )
        )
        assert ev.hidden_fields("hr/employee", fields={"company_id": "north"}) == frozenset({"hourly_cost"})


def test_tier_classification_and_enforcement() -> None:
    ev, _ = _build_erp()

    assert classify_tier(ev.schema, "accounting/number_series", "write") == Tier.TIER_0
    assert classify_tier(ev.schema, "accounting/bill", "read") == Tier.TIER_1
    assert classify_tier(ev.schema, "hr/employee", "read") == Tier.TIER_2
    assert classify_tier(ev.schema, "accounting/order_line", "read") == Tier.TIER_3
    assert classify_tier(ev.schema, "messaging/message", "read") == Tier.TIER_4

    with actor_context(SubjectRef.of("auth/user", "mia")):
        assert ev.compile_filter("accounting/bill", "read", max_tier=Tier.TIER_1) == InField(
            "company_id", frozenset({"north", "west"})
        )
        with pytest.raises(TierViolationError):
            ev.compile_filter("accounting/order_line", "read", max_tier=Tier.TIER_1)
        with pytest.raises(TierViolationError):
            ev.compile_filter("messaging/message", "read", max_tier=Tier.TIER_2)


def test_context_boundaries_anonymous_and_allow_internal() -> None:
    ev, _ = _build_erp()

    with pytest.raises(MissingActorError):
        ev.compile_filter("accounting/bill", "read")

    with actor_context(ANONYMOUS):
        assert ev.compile_filter("accounting/bill", "read") == AllowNone()

    with system_context("nightly-job"):
        assert ev.compile_filter("accounting/bill", "write") == AllowAll()

    with actor_context(SubjectRef.of("auth/user", "ana")):
        assert ev.compile_filter("accounting/number_series", "write") == AllowNone()
        with allow_internal(["accounting/number_series"], reason="accounting.match"):
            assert ev.compile_filter("accounting/number_series", "write") == AllowAll()
            assert ev.compile_filter("accounting/bill", "write") == InField("company_id", frozenset({"north"}))
            # Explicit actor= must never inherit ambient allow_internal or system_context.
            assert (
                ev.compile_filter(
                    "accounting/number_series",
                    "write",
                    actor=SubjectRef.of("auth/user", "mia"),
                )
                == AllowNone()
            )
        assert ev.compile_filter("accounting/number_series", "write") == AllowNone()

    with system_context("bg-job"):
        assert (
            ev.compile_filter("accounting/bill", "write", actor=SubjectRef.of("auth/user", "mia"))
            == AllowNone()
        )


def test_recursive_folder_arrow_and_nested_context_invalidation() -> None:
    schema = parse_zed(
        """
        definition auth/user {}
        definition drive/folder {
            relation viewer: auth/user
            relation parent: drive/folder
            permission view = viewer + parent->view
        }
        """
    )
    mia = SubjectRef.of("auth/user", "mia")
    store = CountingStore(
        [
            RelationshipTuple(ObjectRef.of("drive/folder", "root"), "viewer", mia),
            RelationshipTuple(ObjectRef.of("drive/folder", "child"), "parent", SubjectRef.of("drive/folder", "root")),
            RelationshipTuple(
                ObjectRef.of("drive/folder", "grandchild"),
                "parent",
                SubjectRef.of("drive/folder", "child"),
            ),
        ]
    )
    ev = Evaluator(schema, store)

    with actor_context(mia):
        assert ev.resolve_frontier(mia, "drive/folder", "view") == Frontier(
            frozenset({"root", "child", "grandchild"})
        )
        assert ev.check("drive/folder", "view", resource_id="grandchild") is True

        # Revocation inside a nested system_context must invalidate outer AuthContext.
        with system_context("admin-revoke"):
            ev.delete(RelationshipFilter(object_type="drive/folder", object_id="root", relation="viewer"))
        assert ev.check("drive/folder", "view", resource_id="grandchild") is False


def test_cofinite_exclusion_pinned_subjects_const_filters_and_depth_safety() -> None:
    schema = parse_zed(
        """
        definition auth/user {}
        definition angee/role {
            relation member: auth/user
            permission holder = member
        }
        definition doc/item {
            relation public: auth/user:*
            relation blocked: auth/user
            relation admin_only: angee/role:admin#member
            relation baseline: angee/role // rebac:const={"target_id": "member", "filters": {"is_baseline": true}}

            permission read = public - blocked
            permission manage = admin_only
            permission baseline_read = baseline->holder
            permission empty = nil
        }
        """
    )
    mia = SubjectRef.of("auth/user", "mia")
    guest = SubjectRef.of("auth/user", "guest")
    store = CountingStore(
        [
            RelationshipTuple(ObjectRef.of("doc/item", "*"), "public", SubjectRef.of("auth/user", "*")),
            RelationshipTuple(ObjectRef.of("doc/item", "secret"), "blocked", mia),
            RelationshipTuple(ObjectRef.of("angee/role", "admin"), "member", mia),
            RelationshipTuple(ObjectRef.of("angee/role", "guest"), "member", guest),
            RelationshipTuple(ObjectRef.of("angee/role", "member"), "member", mia),
            RelationshipTuple(
                ObjectRef.of("doc/item", "d1"),
                "admin_only",
                SubjectRef.of("angee/role", "admin", "member"),
            ),
            RelationshipTuple(
                ObjectRef.of("doc/item", "d1"),
                "admin_only",
                SubjectRef.of("angee/role", "guest", "member"),
            ),
        ]
    )
    ev1 = Evaluator(schema, store, max_depth=2)
    ev2 = Evaluator(schema, store, max_depth=2)

    assert classify_tier(schema, "doc/item", "baseline_read") == Tier.TIER_1

    with actor_context(mia):
        # Co-finite frontier stays negated instead of inverting into an allowlist,
        # and omitting resource_id fails closed on Not(DirectIds).
        assert ev1.resolve_frontier(mia, "doc/item", "read") == Frontier(frozenset({"secret"}), negated=True)
        assert ev1.compile_filter("doc/item", "read") == Not(DirectIds(frozenset({"secret"})))
        assert ev1.check_many("doc/item", "read", [("public_doc", {}), ("secret", {})]) == [True, False]
        assert ev1.check("doc/item", "read") is False

        # ConstBinding with filters enforces typed row filters and fails closed in graph resolution.
        assert ev1.compile_filter("doc/item", "baseline_read") == InField("is_baseline", frozenset({True}))
        assert ev1.check("doc/item", "baseline_read", fields={"is_baseline": True}) is True
        assert ev1.check("doc/item", "baseline_read", fields={"is_baseline": False}) is False
        assert ev1.resolve_frontier(mia, "doc/item", "baseline_read").is_empty

        # Pinned subject allows admin, denies guest, and direct store write invalidates ev1 via generation.
        assert ev1.check("doc/item", "manage", resource_id="d1") is True
        assert ev1.check("doc/item", "manage", resource_id="d1", actor=guest) is False
        assert ev1.check("doc/item", "empty", resource_id="d1") is False
        assert ev1.check("missing/type", "read", resource_id="d1") is False

        ev2.delete(RelationshipFilter(object_type="angee/role", object_id="admin", relation="member"))
        assert ev1.check("doc/item", "manage", resource_id="d1") is False

    # Fixed-point at max_depth must keep base ("root") intact even on cycles/deep chains.
    folder_schema = parse_zed(
        """
        definition auth/user {}
        definition drive/folder {
            relation viewer: auth/user
            relation parent: drive/folder
            permission view = viewer + parent->view
        }
        """
    )
    fstore = MemoryTupleStore(
        [
            RelationshipTuple(ObjectRef.of("drive/folder", "root"), "viewer", mia),
            RelationshipTuple(ObjectRef.of("drive/folder", "a"), "parent", SubjectRef.of("drive/folder", "root")),
            RelationshipTuple(ObjectRef.of("drive/folder", "b"), "parent", SubjectRef.of("drive/folder", "a")),
            RelationshipTuple(ObjectRef.of("drive/folder", "root"), "parent", SubjectRef.of("drive/folder", "b")),
        ]
    )
    fev = Evaluator(folder_schema, fstore, max_depth=1)
    with actor_context(mia):
        frontier = fev.resolve_frontier(mia, "drive/folder", "view")
        assert "root" in frontier.ids and "a" in frontier.ids

    # Wide union (>16 terms) must not truncate on binary expression depth.
    wide_terms = " + ".join(f"r{i}" for i in range(20))
    wide_rels = "\n".join(f"relation r{i}: auth/user" for i in range(20))
    wide_schema = parse_zed(
        f"definition auth/user {{}}\ndefinition wide/doc {{\n{wide_rels}\npermission read = {wide_terms}\n}}"
    )
    wide_store = MemoryTupleStore([RelationshipTuple(ObjectRef.of("wide/doc", "d0"), "r0", mia)])
    wide_ev = Evaluator(wide_schema, wide_store)
    with actor_context(mia):
        assert wide_ev.check("wide/doc", "read", resource_id="d0") is True

    # Merging colliding relation + permission names must fail fast.
    with pytest.raises(SchemaError):
        merge_schemas(
            [
                parse_zed("definition clash/item { relation x: auth/user }"),
                parse_zed("definition clash/item { permission x = nil }"),
            ]
        )
