"""Measure Python orchestration overhead without PostgreSQL or FastAPI."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import time

from fastapi_sql_limiter import RateLimiter
from fastapi_sql_limiter.storage import StorageWindow


class InProcessStorage:
    """Minimal adapter for an explicitly non-database benchmark."""

    def __init__(self) -> None:
        self.count = 0

    async def initialize(self) -> None:
        return None

    async def increment_window(self, key: str, window: int) -> StorageWindow:
        self.count += 1
        return StorageWindow(self.count, 0, window, float(window))

    async def cleanup(
        self, expired_before: int | None = None, *, batch_size: int = 1_000
    ) -> int:
        return 0

    async def close(self) -> None:
        return None


async def run(operations: int) -> dict[str, object]:
    storage = InProcessStorage()
    limiter = RateLimiter(storage=storage, set_as_default=False)  # type: ignore[arg-type]
    await limiter.init_db()
    for _ in range(1_000):
        await limiter.check("warmup", limit=operations + 1_000, window=60)

    samples: list[float] = []
    started = time.perf_counter()
    for _ in range(operations):
        before = time.perf_counter()
        await limiter.check("benchmark", limit=operations + 1_000, window=60)
        samples.append((time.perf_counter() - before) * 1_000_000)
    elapsed = time.perf_counter() - started
    samples.sort()
    return {
        "kind": "python-only; excludes PostgreSQL, network, pool, and FastAPI",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "operations": operations,
        "operations_per_second": operations / elapsed,
        "mean_microseconds": statistics.fmean(samples),
        "p50_microseconds": samples[int(len(samples) * 0.50)],
        "p95_microseconds": samples[int(len(samples) * 0.95)],
        "p99_microseconds": samples[int(len(samples) * 0.99)],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--operations", type=int, default=100_000)
    args = parser.parse_args()
    if args.operations < 100:
        parser.error("--operations must be at least 100")
    print(json.dumps(asyncio.run(run(args.operations)), indent=2))


if __name__ == "__main__":
    main()
