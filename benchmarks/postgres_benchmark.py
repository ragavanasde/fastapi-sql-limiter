"""Reproducible PostgreSQL benchmark for the limiter's storage hot path."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg

from fastapi_sql_limiter import PostgresStorage, RateLimiter


def percentile(sorted_samples: list[float], fraction: float) -> float:
    index = min(int(len(sorted_samples) * fraction), len(sorted_samples) - 1)
    return sorted_samples[index]


async def workload(
    limiter: RateLimiter,
    pool: asyncpg.Pool,
    *,
    operations: int,
    concurrency: int,
    contention: str,
    run_id: str,
) -> dict[str, Any]:
    semaphore = asyncio.Semaphore(concurrency)
    samples: list[float] = []
    pool_usage: list[int] = []
    monitoring_complete = asyncio.Event()

    async def monitor_pool() -> None:
        while not monitoring_complete.is_set():
            pool_usage.append(pool.get_size() - pool.get_idle_size())
            await asyncio.sleep(0.001)

    async def operation(index: int) -> int:
        identity = run_id if contention == "high" else f"{run_id}:{index}"
        async with semaphore:
            started = time.perf_counter()
            result = await limiter.check(identity, limit=operations + 1, window=3600)
            samples.append((time.perf_counter() - started) * 1_000)
            return result.remaining

    started = time.perf_counter()
    monitor = asyncio.create_task(monitor_pool())
    try:
        remaining = await asyncio.gather(*(operation(i) for i in range(operations)))
    finally:
        monitoring_complete.set()
        await monitor
    elapsed = time.perf_counter() - started
    samples.sort()
    if contention == "high":
        correctness = sorted(remaining) == list(range(1, operations + 1))
    else:
        correctness = all(value == operations for value in remaining)
    return {
        "contention": contention,
        "concurrency": concurrency,
        "operations": operations,
        "duration_seconds": elapsed,
        "operations_per_second": operations / elapsed,
        "mean_ms": statistics.fmean(samples),
        "p50_ms": percentile(samples, 0.50),
        "p95_ms": percentile(samples, 0.95),
        "p99_ms": percentile(samples, 0.99),
        "peak_pool_connections_in_use": max(pool_usage, default=0),
        "correct_final_counts": correctness,
    }


async def run(args: argparse.Namespace) -> dict[str, Any]:
    parsed = urlparse(args.dsn)
    database_name = parsed.path.lstrip("/")
    if "test" not in database_name.lower() and not args.allow_non_test_database:
        raise SystemExit(
            "Refusing benchmark: database name must contain 'test'. "
            "Use a dedicated database or explicitly pass "
            "--allow-non-test-database."
        )

    pool = await asyncpg.create_pool(
        dsn=args.dsn,
        min_size=args.min_pool_size,
        max_size=args.max_pool_size,
        timeout=args.connect_timeout,
        command_timeout=args.command_timeout,
    )
    if pool is None:  # pragma: no cover - asyncpg typing allows None
        raise RuntimeError("asyncpg did not create a pool")
    table_name = f"fsl_bench_{uuid.uuid4().hex}"
    storage = PostgresStorage(
        pool=pool,
        table_name=table_name,
        acquire_timeout=args.acquire_timeout,
        command_timeout=args.command_timeout,
    )
    limiter = RateLimiter(storage=storage, set_as_default=False)
    try:
        await limiter.init_db()
        async with pool.acquire() as connection:
            postgres_version = await connection.fetchval("SHOW server_version")

        benchmark_started = time.perf_counter()
        results: list[dict[str, Any]] = []
        for contention in ("high", "low"):
            for concurrency in (1, 10, 50, 100):
                await workload(
                    limiter,
                    pool,
                    operations=args.warmup_operations,
                    concurrency=concurrency,
                    contention=contention,
                    run_id=f"warmup:{uuid.uuid4().hex}",
                )
                for repeat in range(1, args.repeats + 1):
                    result = await workload(
                        limiter,
                        pool,
                        operations=args.operations,
                        concurrency=concurrency,
                        contention=contention,
                        run_id=f"bench:{uuid.uuid4().hex}",
                    )
                    result["repeat"] = repeat
                    results.append(result)

        async with pool.acquire() as connection:
            increment_plan = await connection.fetch(
                "EXPLAIN (ANALYZE, BUFFERS, WAL, FORMAT TEXT) "
                + storage._increment_window_sql,
                f"explain:{uuid.uuid4().hex}",
                60,
            )

        # Remove expired rows from an earlier benchmark run before measuring
        # cleanup, so the reported count belongs to this invocation alone.
        while await limiter.cleanup(expired_before=3, batch_size=100_000):
            pass

        explain_cleanup_prefix = f"explain-cleanup:{uuid.uuid4().hex}"
        for index in range(args.cleanup_batch_size):
            await storage.increment(f"{explain_cleanup_prefix}:{index}", 1, 2)
        async with pool.acquire() as connection:
            cleanup_plan = await connection.fetch(
                "EXPLAIN (ANALYZE, BUFFERS, WAL, FORMAT TEXT) "
                + storage._cleanup_sql,
                3,
                args.cleanup_batch_size,
                0,
            )

        cleanup_prefix = f"cleanup:{uuid.uuid4().hex}"
        for index in range(args.cleanup_rows):
            await storage.increment(f"{cleanup_prefix}:{index}", 1, 2)
        cleanup_started = time.perf_counter()
        deleted = 0
        while True:
            batch = await limiter.cleanup(
                expired_before=3,
                batch_size=args.cleanup_batch_size,
            )
            deleted += batch
            if batch == 0:
                break
        cleanup_elapsed = time.perf_counter() - cleanup_started

        return {
            "kind": "PostgreSQL-backed limiter check benchmark",
            "python": platform.python_version(),
            "asyncpg": asyncpg.__version__,
            "postgresql": postgres_version,
            "platform": platform.platform(),
            "processor": platform.processor()
            or os.environ.get("PROCESSOR_IDENTIFIER", "unknown"),
            "logical_processors": os.cpu_count(),
            "topology": {
                "host": parsed.hostname,
                "port": parsed.port or 5432,
                "database": database_name,
                "local_database": parsed.hostname in {"localhost", "127.0.0.1"},
            },
            "warmup_operations_per_workload": args.warmup_operations,
            "repeats": args.repeats,
            "total_benchmark_seconds": time.perf_counter() - benchmark_started,
            "pool": {
                "min_size": args.min_pool_size,
                "max_size": args.max_pool_size,
                "final_size": pool.get_size(),
                "final_idle_size": pool.get_idle_size(),
            },
            "results": results,
            "execution_plans": {
                "increment": [record[0] for record in increment_plan],
                "cleanup": [record[0] for record in cleanup_plan],
            },
            "cleanup": {
                "requested_rows": args.cleanup_rows,
                "deleted_rows": deleted,
                "correct_deleted_rows": deleted == args.cleanup_rows,
                "batch_size": args.cleanup_batch_size,
                "elapsed_seconds": cleanup_elapsed,
            },
        }
    finally:
        await limiter.close()
        try:
            async with pool.acquire() as connection:
                await connection.execute(f"DROP TABLE IF EXISTS {table_name}")
        finally:
            await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", default=os.environ.get("TEST_DATABASE_URL"))
    parser.add_argument("--operations", type=int, default=1_000)
    parser.add_argument("--warmup-operations", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--min-pool-size", type=int, default=1)
    parser.add_argument("--max-pool-size", type=int, default=20)
    parser.add_argument("--connect-timeout", type=float, default=10.0)
    parser.add_argument("--acquire-timeout", type=float, default=5.0)
    parser.add_argument("--command-timeout", type=float, default=10.0)
    parser.add_argument("--cleanup-rows", type=int, default=1_000)
    parser.add_argument("--cleanup-batch-size", type=int, default=250)
    parser.add_argument("--allow-non-test-database", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if not args.dsn:
        parser.error("provide --dsn or TEST_DATABASE_URL")
    if args.operations < 100:
        parser.error("--operations must be at least 100")
    if args.warmup_operations < 1:
        parser.error("--warmup-operations must be positive")
    if args.repeats < 1:
        parser.error("--repeats must be positive")

    result = asyncio.run(run(args))
    output = json.dumps(result, indent=2)
    print(output)
    if args.json:
        args.json.write_text(output + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
