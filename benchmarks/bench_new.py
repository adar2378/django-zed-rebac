from __future__ import annotations

import json
import sys

import django
from bench_common import DB_HOST, DB_NAME, DB_PORT, SCHEMA_ZED, build_grant_tuples, measure
from django.conf import settings

settings.configure(
    DEBUG=True,
    DATABASES={
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": DB_NAME,
            "HOST": DB_HOST,
            "PORT": DB_PORT,
        }
    },
    INSTALLED_APPS=["rebac_django"],
    DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
)
django.setup()

from django.db import connection, models
from rebac_core import (
    Evaluator,
    ObjectRef,
    RelationshipTuple,
    SubjectRef,
    Tier,
    actor_context,
    parse_zed,
    system_context,
)
from rebac_django import DjangoTupleStore, RebacManager, RebacMixin, Relationship, registry


class Company(RebacMixin):
    name = models.CharField(max_length=128)
    objects = RebacManager["Company"]()
    rebac_resource_type = "bench/company"

    class Meta:
        app_label = "rebac_django"
        db_table = "bench_company"
        managed = False


class BankLine(RebacMixin):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    amount = models.IntegerField()
    created_at = models.IntegerField()
    objects = RebacManager["BankLine"]()
    rebac_resource_type = "bench/bank_line"
    rebac_max_tier = Tier.TIER_1

    class Meta:
        app_label = "rebac_django"
        db_table = "bench_bank_line"
        managed = False
        ordering = ["-created_at"]


class Employee(RebacMixin):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    name = models.CharField(max_length=128)
    hourly_cost = models.IntegerField()
    objects = RebacManager["Employee"]()
    rebac_resource_type = "bench/employee"
    rebac_max_tier = Tier.TIER_1

    class Meta:
        app_label = "rebac_django"
        db_table = "bench_employee"
        managed = False
        ordering = ["id"]


def main() -> None:
    with connection.schema_editor() as editor:
        with connection.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS rebac_tuple CASCADE")
        editor.create_model(Relationship)

    schema = parse_zed(SCHEMA_ZED)
    store = DjangoTupleStore()
    ev = Evaluator(schema, store)
    registry.set_evaluator(ev)

    tuples = [
        RelationshipTuple(
            resource=ObjectRef(ot, oid),
            relation=rel,
            subject=SubjectRef(st, sid, srel),
        )
        for ot, oid, rel, st, sid, srel in build_grant_tuples()
    ]
    ev.write(tuples)
    with connection.cursor() as cur:
        cur.execute("ANALYZE rebac_tuple")

    mia = SubjectRef.of("auth/user", "1")
    ana = SubjectRef.of("auth/user", "2")
    late = SubjectRef.of("auth/user", "3")
    outsider = SubjectRef.of("auth/user", "4")
    admin = SubjectRef.of("auth/user", "5")

    with system_context("seed"):
        sample_bill = BankLine.objects.get(pk=1)
        emp_page = list(Employee.objects.filter(company_id=1)[:20])
        bulk_bills = list(BankLine.objects.filter(company_id=1)[:1000])

    def page1(actor: SubjectRef) -> int:
        with actor_context(actor):
            return len(list(BankLine.objects.all()[:20]))

    def exact_count(actor: SubjectRef) -> int:
        with actor_context(actor):
            return BankLine.objects.count()

    def bounded_count(actor: SubjectRef) -> int:
        with actor_context(actor):
            return BankLine.objects.bounded_count(limit=1001)

    def point_check() -> bool:
        with actor_context(late):
            return sample_bill.check_access("read")

    def field_vis_page() -> int:
        with actor_context(mia):
            return sum(len(e.hidden_fields()) for e in emp_page)

    def bulk_check() -> int:
        with actor_context(ana):
            items = [(str(b.pk), {"company": str(b.company_id)}) for b in bulk_bills]
            return sum(ev.check_many("bench/bank_line", "write", items))

    next_id = [10_000_000]

    def create_1() -> int:
        next_id[0] += 1
        pk = next_id[0]
        with actor_context(ana):
            ev.require("bench/bank_line", "write", fields={"company": "1"})
            obj = BankLine.objects.create(id=pk, company_id=1, amount=42, created_at=pk)
            return obj.pk

    def create_1000() -> int:
        base = next_id[0] + 1
        next_id[0] += 1000
        rows = [BankLine(id=base + i, company_id=1, amount=42, created_at=base + i) for i in range(1000)]
        with actor_context(ana):
            ev.require_many("bench/bank_line", "write", [(None, {"company": str(r.company_id)}) for r in rows])
            created = BankLine.objects.bulk_create(rows)
            return len(created)

    def update_1() -> int:
        with actor_context(ana):
            obj = BankLine.objects.get(pk=bulk_bills[0].pk)
            obj.require_access("write")
            obj.amount = (obj.amount + 1) % 1000
            obj.save(update_fields=["amount"])
            return 1

    def update_1000() -> int:
        ids = [b.pk for b in bulk_bills]
        with actor_context(ana):
            return BankLine.objects.for_actor(permission="write").filter(pk__in=ids).update(amount=77)

    def delete_1() -> int:
        next_id[0] += 1
        pk = next_id[0]
        with system_context("bench"):
            BankLine.objects.create(id=pk, company_id=1, amount=1, created_at=pk)
        with actor_context(ana):
            deleted, _ = BankLine.objects.for_actor(permission="write").filter(pk=pk).delete()
            return deleted

    def delete_1000() -> int:
        base = next_id[0] + 1
        next_id[0] += 1000
        rows = [BankLine(id=base + i, company_id=1, amount=1, created_at=base + i) for i in range(1000)]
        with system_context("bench"):
            BankLine.objects.bulk_create(rows)
        with actor_context(ana):
            deleted, _ = (
                BankLine.objects.for_actor(permission="write").filter(pk__gte=base, pk__lt=base + 1000).delete()
            )
            return deleted

    results = {
        "page1_half_100co": measure(lambda: page1(mia)),
        "page1_group_3co": measure(lambda: page1(ana)),
        "page1_late_1co": measure(lambda: page1(late)),
        "page1_outsider_0co": measure(lambda: page1(outsider)),
        "page1_admin": measure(lambda: page1(admin)),
        "exact_count_half": measure(lambda: exact_count(mia)),
        "bounded_count_half": measure(lambda: bounded_count(mia)),
        "point_check_1row": measure(point_check),
        "field_vis_20rows": measure(field_vis_page),
        "bulk_1000_check": measure(bulk_check),
        "create_1_row": measure(create_1),
        "create_1000_rows": measure(create_1000),
        "update_1_row": measure(update_1),
        "update_1000_rows": measure(update_1000),
        "delete_1_row": measure(delete_1),
        "delete_1000_rows": measure(delete_1000),
    }
    print(json.dumps(results))


if __name__ == "__main__":
    main()
