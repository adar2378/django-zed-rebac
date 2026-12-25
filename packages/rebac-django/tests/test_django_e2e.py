from __future__ import annotations

import django
from django.conf import settings

if not settings.configured:
    settings.configure(
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        INSTALLED_APPS=["rebac_django"],
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
    )
    django.setup()

import pytest
from django.db import connection, models, transaction
from django.http import HttpRequest, HttpResponse
from rebac_core import (
    ANONYMOUS,
    AllowAll,
    And,
    DirectIds,
    Evaluator,
    InField,
    MissingActorError,
    Not,
    ObjectRef,
    PermissionDenied,
    RelationshipTuple,
    SubjectRef,
    Tier,
    actor_context,
    allow_internal,
    current_actor,
    evaluate_ir,
    parse_zed,
    system_context,
)
from rebac_django import (
    ActorMiddleware,
    DjangoTupleStore,
    RebacManager,
    RebacMixin,
    Relationship,
    check_composite_indexes,
    check_model_tiers,
    compile_to_q,
    consistent_read,
    registry,
)

SCHEMA_ZED = """
definition auth/user {}

definition auth/group {
    relation member: auth/user | auth/group#member
}

definition arp/company {
    relation member: auth/user | auth/group#member
    relation accountant: auth/user | auth/group#member
    relation hr_admin: auth/user | auth/group#member
    relation blocked: auth/user
}

definition accounting/bill {
    relation company: arp/company // rebac:field=company_id
    permission read = company->member
    permission write = company->accountant
}

definition hr/employee {
    relation company: arp/company // rebac:field=company_id
    permission read = company->member + company->hr_admin
    permission read__hourly_cost = company->hr_admin
}

definition accounting/order_line {
    relation company: arp/company // rebac:field=order.company_id
    permission read = company->member
}
"""


class Bill(RebacMixin):
    """Test bill model scoped by company_id."""

    company_id = models.CharField(max_length=64, null=True, blank=True)
    amount = models.IntegerField(default=0)
    created_at = models.IntegerField(default=0)

    objects = RebacManager["Bill"]()

    rebac_resource_type = "accounting/bill"
    rebac_max_tier = Tier.TIER_1

    class Meta:
        app_label = "rebac_django"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company_id", "-created_at"], name="bill_co_created_idx")]


class Employee(RebacMixin):
    """Test employee model with field-gated hourly_cost and intentionally missing composite index."""

    company_id = models.CharField(max_length=64)
    name = models.CharField(max_length=64)
    hourly_cost = models.IntegerField(default=0)

    objects = RebacManager["Employee"]()

    rebac_resource_type = "hr/employee"
    rebac_max_tier = Tier.TIER_1

    class Meta:
        app_label = "rebac_django"
        ordering = ["name"]


class SlowOrderLine(RebacMixin):
    """Test model violating its declared TIER_1 max_tier."""

    rebac_resource_type = "accounting/order_line"
    rebac_max_tier = Tier.TIER_1

    class Meta:
        app_label = "rebac_django"


@pytest.fixture(scope="module", autouse=True)
def _create_tables() -> None:
    from django.core.management import call_command

    call_command("migrate", verbosity=0)
    existing = set(connection.introspection.table_names())
    with connection.schema_editor() as editor:
        for model in (Bill, Employee, SlowOrderLine):
            if model._meta.db_table not in existing:
                editor.create_model(model)


@pytest.fixture(autouse=True)
def _reset_db() -> None:
    Relationship.objects.all().delete()
    Bill.objects.unscoped().delete()
    Employee.objects.unscoped().delete()
    schema = parse_zed(SCHEMA_ZED)
    store = DjangoTupleStore()
    registry.set_evaluator(Evaluator(schema, store))


def test_queryset_pushdown_bounded_count_and_mixin_access() -> None:
    ev = registry.get_evaluator()
    mia = SubjectRef.of("auth/user", "mia")
    ana = SubjectRef.of("auth/user", "ana")
    nora = SubjectRef.of("auth/user", "nora")
    outsider = SubjectRef.of("auth/user", "tom")

    ev.write(
        [
            RelationshipTuple(ObjectRef.of("auth/group", "acct"), "member", ana),
            RelationshipTuple(ObjectRef.of("arp/company", "north"), "member", mia),
            RelationshipTuple(ObjectRef.of("arp/company", "west"), "member", mia),
            RelationshipTuple(
                ObjectRef.of("arp/company", "north"),
                "accountant",
                SubjectRef.of("auth/group", "acct", "member"),
            ),
            RelationshipTuple(ObjectRef.of("arp/company", "north"), "member", nora),
            RelationshipTuple(ObjectRef.of("arp/company", "north"), "hr_admin", nora),
        ]
    )

    with system_context("seed"):
        b_north = Bill.objects.create(company_id="north", amount=100, created_at=1)
        b_west = Bill.objects.create(company_id="west", amount=200, created_at=2)
        b_south = Bill.objects.create(company_id="south", amount=300, created_at=3)
        for i in range(6):
            Bill.objects.create(company_id="north", amount=i, created_at=10 + i)
        emp = Employee.objects.create(company_id="north", name="Ben", hourly_cost=50)

    # Default-deny when no actor is set.
    with pytest.raises(MissingActorError):
        list(Bill.objects.all())

    # Mia sees north + west bills, never south; bounded_count caps at limit.
    with actor_context(mia):
        visible_ids = set(Bill.objects.values_list("pk", flat=True))
        assert b_north.pk in visible_ids and b_west.pk in visible_ids
        assert b_south.pk not in visible_ids
        assert Bill.objects.bounded_count(limit=5) == 5
        assert b_north.check_access("read") is True
        assert b_north.check_access("write") is False
        with pytest.raises(PermissionDenied):
            b_north.require_access("write")
        assert emp.hidden_fields() == frozenset({"hourly_cost"})

    # Ana can write North bills via nested group; Nora sees hourly_cost; Tom sees nothing.
    with actor_context(ana):
        b_north.require_access("write")
        with allow_internal(["accounting/bill"], reason="internal-reconcile"):
            assert Bill.objects.count() == 9

    with actor_context(nora):
        assert emp.hidden_fields() == frozenset()

    with actor_context(outsider):
        assert Bill.objects.count() == 0


def test_not_in_field_null_parity_between_python_and_sql() -> None:
    with system_context("seed"):
        b_north = Bill.objects.create(company_id="north", amount=1)
        b_south = Bill.objects.create(company_id="south", amount=2)
        b_null = Bill.objects.create(company_id=None, amount=3)

    ir = Not(InField("company_id", frozenset({"north"})))
    sql_ids = set(Bill.objects.unscoped().filter(compile_to_q(ir, model=Bill)).values_list("pk", flat=True))
    py_ids = {
        b.pk
        for b in (b_north, b_south, b_null)
        if evaluate_ir(ir, resource_id=str(b.pk), fields={"company_id": b.company_id})
    }
    assert sql_ids == py_ids == {b_south.pk, b_null.pk}

    # Not(AllowAll()) must deny all rows (never emit empty ~Q()).
    assert Bill.objects.unscoped().filter(compile_to_q(Not(AllowAll()), model=Bill)).count() == 0

    # De Morgan NULL parity for Not(And(...)): b_null (company_id=None, amount=3) must be allowed.
    and_ir = Not(And((InField("company_id", frozenset({"north"})), InField("amount", frozenset({3})))))
    and_sql = set(Bill.objects.unscoped().filter(compile_to_q(and_ir, model=Bill)).values_list("pk", flat=True))
    assert and_sql == {b_north.pk, b_south.pk, b_null.pk}

    # Non-integer DirectIds on an integer-PK model drop uncoercible IDs cleanly without crashing.
    bad_pk_ir = DirectIds(frozenset({"not-an-int", str(b_north.pk)}))
    assert set(Bill.objects.unscoped().filter(compile_to_q(bad_pk_ir, model=Bill)).values_list("pk", flat=True)) == {
        b_north.pk
    }


def test_transaction_rollback_invalidates_cached_frontiers() -> None:
    ev = registry.get_evaluator()
    mia = SubjectRef.of("auth/user", "mia")
    with system_context("seed"):
        Bill.objects.create(company_id="north", amount=10)

    with actor_context(mia):
        assert Bill.objects.count() == 0
        try:
            with transaction.atomic():
                ev.write([RelationshipTuple(ObjectRef.of("arp/company", "north"), "member", mia)])
                assert Bill.objects.count() == 1
                raise RuntimeError("abort")
        except RuntimeError:
            pass
        assert Bill.objects.count() == 0

        # Nested savepoint rollback inside an open outer atomic block must also invalidate.
        with transaction.atomic():
            try:
                with transaction.atomic():
                    ev.write([RelationshipTuple(ObjectRef.of("arp/company", "north"), "member", mia)])
                    assert Bill.objects.count() == 1
                    raise RuntimeError("abort savepoint")
            except RuntimeError:
                pass
            assert Bill.objects.count() == 0


def test_middleware_and_system_checks() -> None:
    seen: list[object] = []

    def view(request: HttpRequest) -> HttpResponse:
        seen.append(current_actor())
        return HttpResponse("ok")

    mw = ActorMiddleware(view)

    req_anon = HttpRequest()
    mw(req_anon)

    class _FakeUser:
        is_authenticated = True
        pk = 42

    req_auth = HttpRequest()
    req_auth.user = _FakeUser()  # type: ignore[assignment]
    mw(req_auth)

    assert seen == [ANONYMOUS, SubjectRef.of("auth/user", "42")]

    tier_errors = check_model_tiers(None)
    assert any(m.id == "rebac.E001" and m.obj is SlowOrderLine for m in tier_errors)

    idx_warnings = check_composite_indexes(None)
    assert any(m.id == "rebac.W101" and m.obj is Employee for m in idx_warnings)
    assert not any(m.obj is Bill for m in idx_warnings)


def test_consistent_read_snapshot_context() -> None:
    ev = registry.get_evaluator()
    mia = SubjectRef.of("auth/user", "mia")
    ev.write([RelationshipTuple(ObjectRef.of("arp/company", "north"), "member", mia)])
    with system_context("seed"):
        Bill.objects.create(company_id="north", amount=10)

    with actor_context(mia):
        with consistent_read():
            assert Bill.objects.count() == 1
        with transaction.atomic(), consistent_read():
            assert Bill.objects.count() == 1
