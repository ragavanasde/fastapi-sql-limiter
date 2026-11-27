# Benchmarks

Benchmarks are evidence tools, not performance promises. Use a disposable,
dedicated PostgreSQL database—never production.

## Database-backed

```console
set TEST_DATABASE_URL=postgresql://postgres:password@127.0.0.1/limiter_test
python benchmarks/postgres_benchmark.py --operations 1000 --repeats 3 --json benchmark.json
```

The script refuses database names without `test` unless the operator supplies
`--allow-non-test-database`. It reports platform and Python/asyncpg/PostgreSQL
versions, pool settings, throughput, mean/P50/P95/P99 latency, final-count
correctness, pool size/idle connections, and cleanup time. It covers
concurrency 1, 10, 50, and 100 with one hot identity and many identities.
Each workload has a warm-up, repeats three times by default, samples peak pool
use, and records `EXPLAIN (ANALYZE, BUFFERS, WAL)` output for increment and
cleanup queries.

It creates `fastapi_sql_limiter_bench` and unique keys only in the selected
database. Delete that dedicated database after use.

## Python-only

```console
python benchmarks/python_benchmark.py --operations 100000
```

This measures limiter orchestration with an in-process adapter. It excludes
PostgreSQL, network, asyncpg pool, and FastAPI costs and must not be reported as
request throughput. It is only a Python overhead regression signal.

With any published result, record raw JSON, CPU, memory, OS, database location
and version, pool settings, operations, warm-up, and concurrency. Do not compare
against Redis without an equivalent controlled workload.

The final local PostgreSQL 18.4 validation result is recorded in
[`benchmark-results/postgresql-18.4-windows-python-3.12.md`](benchmark-results/postgresql-18.4-windows-python-3.12.md),
with raw per-repeat data and execution plans in the adjacent JSON file.
