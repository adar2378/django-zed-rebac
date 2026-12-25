from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg
from bench_common import DB_HOST, DB_NAME, DB_PORT, seed_domain_data

PG_DATA = Path("/tmp/rebac-bench-pg")
BENCH_DIR = Path(__file__).resolve().parent
REBAC_ROOT = BENCH_DIR.parent


def start_postgres() -> None:
    if PG_DATA.exists():
        subprocess.run(["pg_ctl", "-D", str(PG_DATA), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(PG_DATA)
    PG_DATA.mkdir(parents=True)
    subprocess.run(["initdb", "-D", str(PG_DATA), "--no-locale", "-E", "UTF8"], check=True, capture_output=True)
    subprocess.run(
        [
            "pg_ctl",
            "-D",
            str(PG_DATA),
            "-o",
            f"-k {PG_DATA} -p {DB_PORT} -h ''",
            "-l",
            str(PG_DATA / "pg.log"),
            "start",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(["createdb", "-h", str(PG_DATA), "-p", str(DB_PORT), DB_NAME], check=True)


def stop_postgres() -> None:
    if PG_DATA.exists():
        subprocess.run(["pg_ctl", "-D", str(PG_DATA), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(PG_DATA, ignore_errors=True)


def create_domain_tables(*, composite_index: bool) -> None:
    with psycopg.connect(dbname=DB_NAME, host=DB_HOST, port=DB_PORT) as conn, conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS bench_bank_line, bench_employee, bench_company CASCADE")
        cur.execute("CREATE TABLE bench_company (id BIGINT PRIMARY KEY, name TEXT NOT NULL)")
        cur.execute(
            """
            CREATE TABLE bench_bank_line (
                id BIGINT PRIMARY KEY,
                company_id BIGINT NOT NULL REFERENCES bench_company(id),
                amount INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE bench_employee (
                id BIGINT PRIMARY KEY,
                company_id BIGINT NOT NULL REFERENCES bench_company(id),
                name TEXT NOT NULL,
                hourly_cost INTEGER NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX bench_bank_line_company_idx ON bench_bank_line (company_id)")
        cur.execute("CREATE INDEX bench_bank_line_created_idx ON bench_bank_line (created_at DESC)")
        cur.execute("CREATE INDEX bench_employee_company_idx ON bench_employee (company_id)")
        if composite_index:
            cur.execute(
                "CREATE INDEX bench_bank_line_co_created_idx ON bench_bank_line (company_id, created_at DESC)"
            )


def run_script(
    script: str,
    *,
    extra_paths: list[str],
    extra_env: dict[str, str] | None = None,
) -> dict[str, dict[str, object]]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(BENCH_DIR), *extra_paths])
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, str(BENCH_DIR / script)],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(f"--- {script} STDOUT ---\n{proc.stdout}\n--- {script} STDERR ---\n{proc.stderr}", file=sys.stderr)
        proc.check_returncode()
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _clean_bench_writes() -> None:
    with psycopg.connect(dbname=DB_NAME, host=DB_HOST, port=DB_PORT) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM bench_bank_line WHERE id >= 9000000")
        cur.execute("ANALYZE bench_bank_line")


def main() -> None:
    try:
        print("Starting temporary PostgreSQL...")
        start_postgres()

        import importlib.metadata

        old_ver = importlib.metadata.version("django-zed-rebac")
        all_runs: dict[str, dict[str, dict[str, object]]] = {}
        for label, composite in [("single_idx", False), ("composite_idx", True)]:
            print(f"\n--- Creating tables & seeding 500k bank_lines + 100k employees ({label}) ---")
            create_domain_tables(composite_index=composite)
            seed_domain_data()

            print(f"Running django-zed-rebac {old_ver} keys=off ({label})...")
            all_runs[f"old_{label}"] = run_script("bench_old.py", extra_paths=[])
            _clean_bench_writes()

            print(f"Running django-zed-rebac {old_ver} keys=on ({label})...")
            all_runs[f"keys_{label}"] = run_script(
                "bench_old.py",
                extra_paths=[],
                extra_env={"BENCH_ROW_SCOPE": "keys"},
            )
            _clean_bench_writes()

            print(f"Running rebac-core + rebac-django ({label})...")
            all_runs[f"new_{label}"] = run_script(
                "bench_new.py",
                extra_paths=[
                    str(REBAC_ROOT / "packages/rebac-core/src"),
                    str(REBAC_ROOT / "packages/rebac-django/src"),
                ],
            )

        out_path = BENCH_DIR / "results.json"
        out_path.write_text(json.dumps(all_runs, indent=2), encoding="utf-8")

        cases = list(all_runs["old_single_idx"].keys())
        print(f"\n=== POSTGRESQL BENCHMARK: django-zed-rebac {old_ver} (off vs keys) vs NEW (composite index) ===")
        header = f"{'Case':<22} | {f'{old_ver} off':>18} | {f'{old_ver} keys':>18} | {'New (rebac-django)':>18}"
        print(header)
        print("-" * len(header))
        for case in cases:
            cols = []
            for key in ("old_composite_idx", "keys_composite_idx", "new_composite_idx"):
                r = all_runs[key][case]
                cols.append(f"{r['ms']:>8.2f}ms ({r['queries']}q)")
            print(f"{case:<22} | {cols[0]:>18} | {cols[1]:>18} | {cols[2]:>18}")

        print(f"\nSaved full JSON results to {out_path}")
    finally:
        stop_postgres()


if __name__ == "__main__":
    main()
