# PostgreSQL 18.4 local benchmark

Run on 2026-11-27 against the dedicated local
`fastapi_sql_limiter_test` database. This measures storage-level
`RateLimiter.check` calls. It does not measure FastAPI HTTP throughput and is
not a comparison with Redis or another limiter.

## Environment

- Computer: ASUS ROG Zephyrus G14 GA401II
- Processor: AMD Ryzen 5 4600HS, 12 logical processors
- Memory: 16,556,294,144 bytes (approximately 15.42 GiB)
- Operating system: Windows 11, build 10.0.26300
- Python: 3.12.0
- asyncpg: 0.32.0
- PostgreSQL: 18.4 on `127.0.0.1:5432`
- Pool: minimum 1, maximum 20 connections
- Workload: 1,000 measured operations per run, 100 warm-up operations per
  workload, three repeats
- Concurrency: 1, 10, 50, and 100
- Contention: one shared identity (`high`) and one identity per operation
  (`low`)

The table reports the median result from three measured repeats.

| Contention | Concurrency | Ops/s | Mean ms | P50 ms | P95 ms | P99 ms | Peak pool use | Exact counts |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| High | 1 | 505.19 | 1.902 | 1.870 | 2.421 | 2.595 | 1 | Yes |
| High | 10 | 1,295.21 | 7.018 | 7.012 | 8.787 | 10.630 | 10 | Yes |
| High | 50 | 1,420.96 | 32.465 | 17.561 | 103.506 | 218.032 | 20 | Yes |
| High | 100 | 1,380.70 | 65.975 | 17.974 | 331.862 | 541.506 | 20 | Yes |
| Low | 1 | 477.61 | 2.001 | 2.001 | 2.486 | 2.724 | 1 | Yes |
| Low | 10 | 1,290.68 | 6.995 | 6.942 | 8.361 | 9.913 | 10 | Yes |
| Low | 50 | 1,432.31 | 31.910 | 31.994 | 55.535 | 80.532 | 20 | Yes |
| Low | 100 | 1,458.57 | 62.685 | 63.834 | 116.224 | 120.525 | 20 | Yes |

Cleanup removed exactly 1,000 expired rows in four batches of 250 in 33.78
milliseconds. The analyzed increment completed in 0.195 milliseconds and used
the primary-key conflict arbiter. The analyzed 250-row cleanup completed in
9.181 milliseconds and used the expiry index to identify rows.

Throughput flattened once concurrency exceeded the 20-connection pool. The
hot-key workload also showed substantially higher P95/P99 latency at
concurrency 50 and 100 because PostgreSQL must serialize updates to one row.
These are expected workload and pool limits; no speculative optimization was
applied.

The complete per-repeat measurements and execution plans are in
[`postgresql-18.4-windows-python-3.12.json`](postgresql-18.4-windows-python-3.12.json).
