"""Functional smoke test intended to run against an installed distribution."""

from __future__ import annotations

import asyncio

from fastapi_sql_limiter import RateLimiter
from fastapi_sql_limiter.storage import StorageWindow


class SmokeStorage:
    def __init__(self) -> None:
        self.count = 0

    async def initialize(self) -> None:
        return None

    async def increment_window(self, key: str, window: int) -> StorageWindow:
        self.count += 1
        return StorageWindow(self.count, 100, 100 + window, float(window))

    async def increment(self, key: str, window_start: int, expires_at: int) -> int:
        self.count += 1
        return self.count

    async def cleanup(
        self,
        expired_before: int | None = None,
        *,
        batch_size: int = 1_000,
    ) -> int:
        return 0

    async def close(self) -> None:
        return None


async def smoke_test() -> None:
    limiter = RateLimiter(
        storage=SmokeStorage(),
        set_as_default=False,
    )
    await limiter.init_db()
    first = await limiter.check("installed-package", limit=1, window=60)
    second = await limiter.check("installed-package", limit=1, window=60)
    assert first.allowed is True
    assert first.remaining == 0
    assert second.allowed is False
    assert second.reset_at == 160
    await limiter.close()


if __name__ == "__main__":
    asyncio.run(smoke_test())
    print("installed distribution smoke test: OK")
