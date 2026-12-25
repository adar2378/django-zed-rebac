from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from typing import Any

import psycopg
from django.db import connection

DB_NAME = "rebac_bench"
DB_PORT = 5439
DB_HOST = "/tmp/rebac-bench-pg"

NUM_COMPANIES = 200
NUM_BANK_LINES = 500_000
NUM_EMPLOYEES = 100_000

SCHEMA_ZED = """
definition auth/user {}

definition angee/role {
    relation member: auth/user | auth/group#member
    permission holder = member
}

definition auth/group {
    relation member: auth/user | auth/group#member
}

definition bench/company {
    relation member: auth/user | auth/group#member
    relation accountant: auth/user | auth/group#member
    relation hr_admin: auth/user | auth/group#member

    permission ledger_reader = member + accountant + hr_admin
    permission ledger_editor = accountant
}

definition bench/bank_line {
    relation admin: angee/role // rebac:const=admin
    relation company: bench/company // rebac:field=company

    permission read = company->ledger_reader + admin->holder
    permission write = company->ledger_editor + admin->holder
    permission create = write
    permission delete = write
}

definition bench/employee {
    relation admin: angee/role // rebac:const=admin
    relation company: bench/company // rebac:field=company

    permission read = company->ledger_reader + admin->holder
    permission read__hourly_cost = company->hr_admin + admin->holder
}
"""


def seed_domain_data() -> None:
    """Seed 200 companies, 500k bank lines, and 100k employees via Postgres COPY."""
    with psycopg.connect(dbname=DB_NAME, host=DB_HOST, port=DB_PORT) as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE bench_bank_line, bench_employee, bench_company RESTART IDENTITY CASCADE")

        with cur.copy("COPY bench_company (id, name) FROM STDIN") as copy:
            for cid in range(1, NUM_COMPANIES + 1):
                copy.write_row((cid, f"Company {cid}"))

        # Company 200 has all its 2,500 rows at the very oldest created_at (1..2500),
        # so scanning by created_at DESC passes 497,500 rows of other companies first.
        with cur.copy("COPY bench_bank_line (id, company_id, amount, created_at) FROM STDIN") as copy:
            late_rows = 2_500
            for idx in range(1, late_rows + 1):
                copy.write_row((idx, NUM_COMPANIES, idx % 1000, idx))
            other_count = NUM_COMPANIES - 1
            for idx in range(late_rows + 1, NUM_BANK_LINES + 1):
                cid = ((idx - 1) % other_count) + 1
                copy.write_row((idx, cid, idx % 1000, idx))

        with cur.copy("COPY bench_employee (id, company_id, name, hourly_cost) FROM STDIN") as copy:
            for idx in range(1, NUM_EMPLOYEES + 1):
                cid = ((idx - 1) % NUM_COMPANIES) + 1
                copy.write_row((idx, cid, f"Employee {idx}", 30 + (idx % 70)))

        cur.execute("ANALYZE bench_company")
        cur.execute("ANALYZE bench_bank_line")
        cur.execute("ANALYZE bench_employee")


def build_grant_tuples() -> list[tuple[str, str, str, str, str, str]]:
    """Return raw (obj_type, obj_id, rel, sub_type, sub_id, sub_rel) tuples for the benchmark."""
    tuples: list[tuple[str, str, str, str, str, str]] = [
        # User 1 (mia_half): direct member of 100 of 200 companies (1..100)
        *[("bench/company", str(cid), "member", "auth/user", "1", "") for cid in range(1, 101)],
        # User 2 (ana_group): in group 10, which is accountant at companies 1, 2, 3
        ("auth/group", "10", "member", "auth/user", "2", ""),
        ("bench/company", "1", "accountant", "auth/group", "10", "member"),
        ("bench/company", "2", "accountant", "auth/group", "10", "member"),
        ("bench/company", "3", "accountant", "auth/group", "10", "member"),
        # User 3 (late_one): member of ONLY company 200 (the late-row company!)
        ("bench/company", str(NUM_COMPANIES), "member", "auth/user", "3", ""),
        # User 4 (outsider): 0 grants
        # User 5 (admin): global admin role
        ("angee/role", "admin", "member", "auth/user", "5", ""),
        # User 6 (nora_hr): hr_admin at company 1
        ("bench/company", "1", "hr_admin", "auth/user", "6", ""),
    ]
    return tuples


def measure(fn: Callable[[], Any], *, rounds: int = 5) -> dict[str, Any]:
    """Warm up once, then measure median latency (ms) and SQL query count over rounds."""
    fn()
    timings: list[float] = []
    queries = 0
    last_result: Any = None
    for _ in range(rounds):
        connection.queries_log.clear()
        t0 = time.perf_counter()
        last_result = fn()
        timings.append((time.perf_counter() - t0) * 1000.0)
        queries = len(connection.queries)
    return {
        "ms": round(statistics.median(timings), 2),
        "queries": queries,
        "result": last_result,
    }
