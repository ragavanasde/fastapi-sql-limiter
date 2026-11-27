"""Reuse a caller-owned asyncpg pool for direct rate-limit checks."""

from __future__ import annotations

import asyncio
import os

import asyncpg

from fastapi_sql_limiter import PostgresStorage, RateLimiter


async def main() -> None:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], max_size=10)
    if pool is None:  # asyncpg's annotations allow None
        raise RuntimeError("Could not create the PostgreSQL pool")
    try:
        storage = PostgresStorage(pool=pool, create_schema=False)
        limiter = RateLimiter(storage=storage, set_as_default=False)
        await limiter.init_db()
        result = await limiter.check("account:42", limit=100, window=60)
        print(result)
        await limiter.close()  # Does not close the caller-owned pool.
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
