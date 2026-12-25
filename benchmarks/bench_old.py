from __future__ import annotations

import json
import os
import sys

import django
from bench_common import DB_HOST, DB_NAME, DB_PORT, SCHEMA_ZED, build_grant_tuples, measure
from django.conf import settings

USE_COMPOSITE = os.environ.get("BENCH_COMPOSITE_INDEX", "0") == "1"
ROW_SCOPE = os.environ.get("BENCH_ROW_SCOPE", "")

_extra_settings: dict[str, object] = {}
if ROW_SCOPE:
    _extra_settings["REBAC_ROW_SCOPE"] = ROW_SCOPE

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
    INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "rebac", "bench_app.BenchConfig"],
    DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
    REBAC_ENABLED=True,
    REBAC_STRICT_MODE=True,
    REBAC_AUDIT_ENABLED=False,
    **_extra_settings,
)
django.setup()

from django.core.management import call_command
from django.db import connection, models
from rebac import (
    ObjectRef,
    RebacMixin,
    RelationshipTuple,
    SubjectRef,
    actor_context,
    evaluator_scope,
    system_context,
    write_relationships,
)
from rebac.field_visibility import redacted_fields
from rebac.testing import install_schema


class Company(RebacMixin):
    name = models.CharField(max_length=128)

    class Meta:
        app_label = "bench"
        db_table = "bench_company"
        managed = False
        rebac_resource_type = "bench/company"


class BankLine(RebacMixin):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    amount = models.IntegerField()
    created_at = models.IntegerField()

    class Meta:
        app_label = "bench"
        db_table = "bench_bank_line"
        managed = False
        ordering = ["-created_at"]
        rebac_resource_type = "bench/bank_line"


class Employee(RebacMixin):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    name = models.CharField(max_length=128)
    hourly_cost = models.IntegerField()

    class Meta:
        app_label = "bench"
        db_table = "bench_employee"
        managed = False
        ordering = ["id"]
        rebac_resource_type = "bench/employee"


def main() -> None:
    call_command("migrate", verbosity=0)
    install_schema(SCHEMA_ZED)

    tuples = [
        RelationshipTuple(
            resource=ObjectRef(ot, oid),
            relation=rel,
            subject=SubjectRef.of(st, sid, srel),
        )
        for ot, oid, rel, st, sid, srel in build_grant_tuples()
    ]
    with system_context(reason="bench"):
        write_relationships(tuples)
        with connection.cursor() as cur:
            cur.execute("ANALYZE")

    mia = SubjectRef.of("auth/user", "1")
    ana = SubjectRef.of("auth/user", "2")
    late = SubjectRef.of("auth/user", "3")
    outsider = SubjectRef.of("auth/user", "4")
    admin = SubjectRef.of("auth/user", "5")

    with system_context(reason="bench"):
        sample_bill = BankLine.objects.get(pk=1)
        emp_page = list(Employee.objects.filter(company_id=1)[:20])
        bulk_bills = list(BankLine.objects.filter(company_id=1)[:1000])

    def page1(actor: SubjectRef) -> int:
        with actor_context(actor), evaluator_scope():
            return len(list(BankLine.objects.all()[:20]))

    def exact_count(actor: SubjectRef) -> int:
        with actor_context(actor), evaluator_scope():
            return BankLine.objects.count()

    def bounded_count(actor: SubjectRef) -> int:
        with actor_context(actor), evaluator_scope():
            return BankLine.objects.order_by().values_list("pk")[:1001].count()

    def point_check() -> bool:
        with actor_context(late), evaluator_scope():
            return BankLine.objects.filter(pk=sample_bill.pk).exists()

    def field_vis_page() -> int:
        with actor_context(mia), evaluator_scope():
            return sum(len(redacted_fields(e)) for e in emp_page)

    def bulk_check() -> int:
        with actor_context(ana), evaluator_scope():
            return BankLine.objects.filter(pk__in=[b.pk for b in bulk_bills]).count()

    next_id = [9_000_000]

    def create_1() -> int:
        next_id[0] += 1
        pk = next_id[0]
        with actor_context(ana), evaluator_scope():
            obj = BankLine.objects.create(id=pk, company_id=1, amount=42, created_at=pk)
            return obj.pk

    def create_1000() -> int:
        base = next_id[0] + 1
        next_id[0] += 1000
        rows = [BankLine(id=base + i, company_id=1, amount=42, created_at=base + i) for i in range(1000)]
        with actor_context(ana), evaluator_scope():
            created = BankLine.objects.bulk_create(rows)
            return len(created)

    def update_1() -> int:
        with actor_context(ana), evaluator_scope():
            obj = BankLine.objects.get(pk=bulk_bills[0].pk)
            obj.amount = (obj.amount + 1) % 1000
            obj.save(update_fields=["amount"])
            return 1

    def update_1000() -> int:
        ids = [b.pk for b in bulk_bills]
        with actor_context(ana), evaluator_scope():
            return BankLine.objects.filter(pk__in=ids).update(amount=77)

    def delete_1() -> int:
        next_id[0] += 1
        pk = next_id[0]
        with system_context(reason="bench"):
            BankLine.objects.create(id=pk, company_id=1, amount=1, created_at=pk)
        with actor_context(ana), evaluator_scope():
            deleted, _ = BankLine.objects.filter(pk=pk).delete()
            return deleted

    def delete_1000() -> int:
        base = next_id[0] + 1
        next_id[0] += 1000
        rows = [BankLine(id=base + i, company_id=1, amount=1, created_at=base + i) for i in range(1000)]
        with system_context(reason="bench"):
            BankLine.objects.bulk_create(rows)
        with actor_context(ana), evaluator_scope():
            deleted, _ = BankLine.objects.filter(pk__gte=base, pk__lt=base + 1000).delete()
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
