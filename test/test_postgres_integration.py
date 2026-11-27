import asyncio
import os
import re
import uuid
from collections.abc import Iterator

import asyncpg
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from fastapi_sql_limiter import PostgresStorage, RateLimiter, rate_limit

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_RUNTIME_DATABASE_URL = os.environ.get("TEST_RUNTIME_DATABASE_URL")
REQUIRE_POSTGRES_INTEGRATION = os.environ.get("REQUIRE_POSTGRES_INTEGRATION") == "1"

if REQUIRE_POSTGRES_INTEGRATION and (
    not TEST_DATABASE_URL or not TEST_RUNTIME_DATABASE_URL
):
    raise RuntimeError(
        "PostgreSQL integration is required but TEST_DATABASE_URL or "
        "TEST_RUNTIME_DATABASE_URL is missing"
    )

requires_postgres = pytest.mark.skipif(
    TEST_DATABASE_URL is None,
    reason="TEST_DATABASE_URL is not configured",
)


@pytest.fixture
def postgres_table_name() -> Iterator[str]:
    """Provide and remove a table private to one integration test."""

    table = f"fsl_it_{uuid.uuid4().hex}"
    assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", table)
    try:
        yield table
    finally:
        if TEST_DATABASE_URL is not None:

            async def drop_test_tables() -> None:
                connection = await asyncpg.connect(TEST_DATABASE_URL)
                try:
                    await connection.execute(f"DROP TABLE IF EXISTS {table}_ddl")
                    await connection.execute(f"DROP TABLE IF EXISTS {table}")
                finally:
                    await connection.close()

            asyncio.run(drop_test_tables())


async def boundary_safe_window() -> int:
    """Choose a window whose next database-clock boundary is not imminent."""

    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(TEST_DATABASE_URL)
    try:
        database_epoch = await connection.fetchval(
            "SELECT floor(extract(epoch FROM statement_timestamp()))::bigint"
        )
    finally:
        await connection.close()
    assert isinstance(database_epoch, int)
    return database_epoch + 60


@pytest.mark.integration
@requires_postgres
def test_postgres_distributed_correctness_and_cleanup(
    postgres_table_name: str,
) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        dsn = TEST_DATABASE_URL
        table = postgres_table_name
        first = PostgresStorage(dsn, table_name=table)
        second = PostgresStorage(dsn, table_name=table, create_schema=False)
        first_limiter = RateLimiter(storage=first, set_as_default=False)
        second_limiter = RateLimiter(storage=second, set_as_default=False)
        shared_key = f"shared:{uuid.uuid4().hex}"
        isolated_key = f"isolated:{uuid.uuid4().hex}"
        cleanup_prefix = f"cleanup:{uuid.uuid4().hex}"
        try:
            await first_limiter.init_db()
            await second_limiter.init_db()
            window = await boundary_safe_window()
            results = await asyncio.gather(
                *(
                    (first_limiter if index % 2 else second_limiter).check(
                        shared_key,
                        limit=50,
                        window=window,
                    )
                    for index in range(50)
                )
            )
            assert sorted(result.remaining for result in results) == list(range(50))
            assert all(result.allowed for result in results)

            rejected = await second_limiter.check(
                shared_key, limit=50, window=window
            )
            assert rejected.allowed is False
            isolated = await first_limiter.check(
                isolated_key, limit=1, window=window
            )
            assert isolated.allowed is True

            for index in range(15):
                await first.increment(f"{cleanup_prefix}:{index}", 1, 2)
            assert await first.cleanup(expired_before=3, batch_size=10) == 10
            assert await second.cleanup(expired_before=3, batch_size=10) == 5
            assert await first.cleanup(expired_before=3, batch_size=10) == 0
        finally:
            await second_limiter.close()
            await first_limiter.close()

    asyncio.run(exercise_storage())


@pytest.mark.integration
@requires_postgres
def test_postgres_window_metadata_uses_database_time(
    postgres_table_name: str,
) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        storage = PostgresStorage(
            TEST_DATABASE_URL,
            table_name=postgres_table_name,
        )
        key = f"integration:{uuid.uuid4().hex}"
        try:
            await storage.initialize()
            state = await storage.increment_window(key, 60)
            assert state.count == 1
            assert state.reset_at == state.window_start + 60
            assert 0 <= state.retry_after <= 60
        finally:
            await storage.close()

    asyncio.run(exercise_storage())


@pytest.mark.integration
@requires_postgres
def test_postgres_window_transition_and_key_isolation(
    postgres_table_name: str,
) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        storage = PostgresStorage(
            TEST_DATABASE_URL,
            table_name=postgres_table_name,
        )
        prefix = uuid.uuid4().hex
        try:
            await storage.initialize()
            first = await storage.increment_window(f"{prefix}:a", 1)
            isolated = await storage.increment_window(f"{prefix}:b", 1)
            assert first.count == isolated.count == 1
            await asyncio.sleep(first.retry_after + 0.1)
            next_window = await storage.increment_window(f"{prefix}:a", 1)
            assert next_window.count == 1
            assert next_window.window_start > first.window_start
        finally:
            await storage.close()

    asyncio.run(exercise_storage())


@pytest.mark.integration
@requires_postgres
def test_postgres_cleanup_concurrency_and_caller_owned_pool(
    postgres_table_name: str,
) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        table = postgres_table_name
        bootstrap = PostgresStorage(TEST_DATABASE_URL, table_name=table)
        try:
            await bootstrap.initialize()
        finally:
            await bootstrap.close()

        pool = await asyncpg.create_pool(
            TEST_DATABASE_URL,
            min_size=1,
            max_size=10,
        )
        assert pool is not None
        storage = PostgresStorage(pool=pool, table_name=table, create_schema=False)
        prefix = uuid.uuid4().hex
        try:
            await storage.initialize()
            for index in range(20):
                await storage.increment(f"expired:{prefix}:{index}", 1, 2)
            window = await boundary_safe_window()
            cleanup, *states = await asyncio.gather(
                storage.cleanup(expired_before=3, batch_size=10),
                *(
                    storage.increment_window(f"active:{prefix}", window)
                    for _ in range(30)
                ),
            )
            assert cleanup == 10
            assert sorted(state.count for state in states) == list(range(1, 31))
            await storage.close()
            assert await pool.fetchval("SELECT 1") == 1
        finally:
            await storage.close()
            await pool.close()

    asyncio.run(exercise_storage())


@pytest.mark.integration
@requires_postgres
def test_postgres_pool_and_command_timeouts(postgres_table_name: str) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        table = postgres_table_name
        bootstrap = PostgresStorage(TEST_DATABASE_URL, table_name=table)
        try:
            await bootstrap.initialize()
        finally:
            await bootstrap.close()

        exhausted_pool = await asyncpg.create_pool(
            TEST_DATABASE_URL,
            min_size=1,
            max_size=1,
        )
        assert exhausted_pool is not None
        exhausted = PostgresStorage(
            pool=exhausted_pool,
            table_name=table,
            create_schema=False,
            acquire_timeout=0.05,
        )
        try:
            await exhausted.initialize()
            async with exhausted_pool.acquire():
                with pytest.raises(asyncio.TimeoutError):
                    await exhausted.increment_window(
                        f"pool:{uuid.uuid4().hex}", 60
                    )
        finally:
            await exhausted.close()
            await exhausted_pool.close()

        lock_pool = await asyncpg.create_pool(
            TEST_DATABASE_URL,
            min_size=1,
            max_size=2,
        )
        assert lock_pool is not None
        timed = PostgresStorage(
            pool=lock_pool,
            table_name=table,
            create_schema=False,
            command_timeout=0.05,
        )
        try:
            await timed.initialize()
            key = f"lock:{uuid.uuid4().hex}"
            state = await timed.increment_window(key, 60)
            async with lock_pool.acquire() as connection:
                async with connection.transaction():
                    await connection.execute(
                        f"SELECT 1 FROM {table} "
                        "WHERE bucket_key = $1 AND window_start = $2 FOR UPDATE",
                        key,
                        state.window_start,
                    )
                    with pytest.raises(asyncio.TimeoutError):
                        await timed.increment_window(key, 60)
        finally:
            await timed.close()
            await lock_pool.close()

    asyncio.run(exercise_storage())


@pytest.mark.integration
@requires_postgres
def test_postgres_fastapi_namespaces_and_fail_closed_outage(
    postgres_table_name: str,
) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        pool = await asyncpg.create_pool(TEST_DATABASE_URL, min_size=1, max_size=4)
        assert pool is not None
        storage = PostgresStorage(
            pool=pool,
            table_name=postgres_table_name,
        )
        limiter = RateLimiter(storage=storage, set_as_default=False)
        try:
            await limiter.init_db()
            window = await boundary_safe_window()
            app = FastAPI()

            @app.get("/first")
            @rate_limit(limit=1, window=window, limiter=limiter)
            async def first() -> dict[str, bool]:
                return {"ok": True}

            @app.get("/second")
            @rate_limit(limit=1, window=window, limiter=limiter)
            async def second() -> dict[str, bool]:
                return {"ok": True}

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get("/first")).status_code == 200
                assert (await client.get("/second")).status_code == 200
                assert (await client.get("/first")).status_code == 429
                await pool.close()
                unavailable = await client.get("/second")
                assert unavailable.status_code == 503
                assert unavailable.json() == {
                    "detail": "Rate limiting service unavailable"
                }
        finally:
            await limiter.close()
            if not pool.is_closing():
                await pool.close()

    asyncio.run(exercise_storage())


@pytest.mark.integration
@requires_postgres
@pytest.mark.skipif(
    TEST_RUNTIME_DATABASE_URL is None,
    reason="TEST_RUNTIME_DATABASE_URL is not configured",
)
def test_postgres_least_privilege_runtime_role(
    postgres_table_name: str,
) -> None:
    async def exercise_storage() -> None:
        assert TEST_DATABASE_URL is not None
        assert TEST_RUNTIME_DATABASE_URL is not None
        table = postgres_table_name
        admin = PostgresStorage(TEST_DATABASE_URL, table_name=table)
        try:
            await admin.initialize()

            runtime_connection = await asyncpg.connect(TEST_RUNTIME_DATABASE_URL)
            try:
                runtime_role = await runtime_connection.fetchval(
                    "SELECT current_user"
                )
            finally:
                await runtime_connection.close()
            assert isinstance(runtime_role, str)
            assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", runtime_role)
            quoted_role = f'"{runtime_role}"'

            admin_connection = await asyncpg.connect(TEST_DATABASE_URL)
            try:
                await admin_connection.execute(
                    "REVOKE CREATE ON SCHEMA public FROM PUBLIC"
                )
                await admin_connection.execute(
                    f"GRANT USAGE ON SCHEMA public TO {quoted_role}"
                )
                await admin_connection.execute(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} "
                    f"TO {quoted_role}"
                )
            finally:
                await admin_connection.close()

            runtime = PostgresStorage(
                TEST_RUNTIME_DATABASE_URL,
                table_name=table,
                create_schema=False,
            )
            try:
                await runtime.initialize()
                key = f"least-privilege:{uuid.uuid4().hex}"
                state = await runtime.increment_window(key, 60)
                assert state.count == 1
                await runtime.cleanup(expired_before=0, batch_size=1)
            finally:
                await runtime.close()

            forbidden = PostgresStorage(
                TEST_RUNTIME_DATABASE_URL,
                table_name=f"{table}_ddl",
            )
            try:
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await forbidden.initialize()
            finally:
                await forbidden.close()
        finally:
            await admin.close()

    asyncio.run(exercise_storage())
