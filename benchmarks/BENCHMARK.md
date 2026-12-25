# PostgreSQL Benchmark: Read, Create, Update & Delete

Measured on a fresh local PostgreSQL instance with 200 companies, **500,000 `bank_line` rows**, and **100,000 `employee` rows** (median of 5 warm runs, composite `(company_id, created_at DESC)` index enabled on both). Raw output in `results.json`.

| Operation | `django-zed-rebac 0.50.4` | `rebac-core + rebac-django` | Speedup |
|---|---:|---:|---:|
| **READ** · Page 1 — Half companies (100/200) | 901.81 ms (2q) | **2.64 ms (6q)** | **342×** |
| **READ** · Page 1 — Group indirect (1 grp → 3 co) | 78.29 ms (2q) | **3.34 ms (11q)** | **23×** |
| **READ** · Page 1 — Late-row 1 company (497k skipped) | 66.23 ms (2q) | **2.10 ms (6q)** | **32×** |
| **READ** · Page 1 — Outsider (0 companies) | 2.74 ms (2q) | **2.62 ms (5q)** | **1.0×** |
| **READ** · Page 1 — Global Admin | 3.33 ms (3q) | **1.95 ms (6q)** | **1.7×** |
| **READ** · Exact `COUNT(*)` — Half companies | 874.80 ms (2q) | **10.17 ms (6q)** | **86×** |
| **READ** · Bounded `COUNT` (`1,001`) — Half co | 6.87 ms (2q) | **2.78 ms (6q)** | **2.5×** |
| **READ** · Point check (1 row) | 2.88 ms (2q) | **1.40 ms (5q)** | **2.1×** |
| **READ** · Bulk check (1,000 rows) | 54.09 ms (2q) | **2.75 ms (6q)** | **20×** |
| **CREATE** · 1 row | 4.51 ms (9q) | **3.15 ms (11q)** | **1.4×** |
| **CREATE** · 1,000 rows (`bulk_create`) | 913.70 ms (**1,005q**) | **20.12 ms (11q)** | **45× (91× fewer SQL)** |
| **UPDATE** · 1 row | 5.85 ms (8q) | **4.39 ms (12q)** | **1.3×** |
| **UPDATE** · 1,000 rows | 439.34 ms (66q) | **13.25 ms (7q)** | **33×** |
| **DELETE** · 1 row | 12.92 ms (24q) | **2.40 ms (10q)** | **5.4×** |
| **DELETE** · 1,000 rows | **7,439.92 ms (100q)** | **19.00 ms (10q)** | **392×** |
