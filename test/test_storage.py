import asyncio
from typing import Any, List, Tuple

import pytest

from fastapi_sql_limiter import PostgresStorage, StorageNotInitializedError


class FakeConnection:
    def __init__(self) -> None:
        self.executions: List[Tuple[str, Tuple[Any, ...]]] = []
        self.fetches: List[Tuple[str, Tuple[Any, ...]]] = []
        self.command_timeouts: List[float | None] = []

    async def execute(
        self, sql: str, *args: Any, timeout: float | None = None
    ) -> str:
        self.command_timeouts.append(timeout)
        self.executions.append((sql, args))
        if "DELETE FROM" in sql:
            return "DELETE 3"
        return "OK"

    async def fetchval(
        self, sql: str, *args: Any, timeout: float | None = None
    ) -> int:
        self.command_timeouts.append(timeout)
        self.fetches.append((sql, args))
        return 2

    async def fetchrow(
        self, sql: str, *args: Any, timeout: float | None = None
    ) -> dict:
        self.command_timeouts.append(timeout)
        self.fetches.append((sql, args))
        return {
            "request_count": 2,
            "window_start": 100,
            "expires_at": 110,
            "retry_after": 9.25,
        }


class Acquisition:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> FakeConnection:
        return self.connection

    async def __aexit__(self, *args: object) -> None:
        return None


class FakePool:
    def __init__(self) -> None:
        self.connection = FakeConnection()
        self.closed = False
        self.acquire_timeouts: List[float] = []

    def acquire(self, *, timeout: float) -> Acquisition:
        self.acquire_timeouts.append(timeout)
        return Acquisition(self.connection)

    async def close(self) -> None:
        self.closed = True


def test_initialize_creates_schema_and_atomic_increment() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool)

    asyncio.run(storage.initialize())
    count = asyncio.run(storage.increment("bucket", 100, 110))

    assert count == 2
    assert len(pool.connection.executions) == 2
    create_table_sql = pool.connection.executions[0][0]
    assert "CREATE TABLE IF NOT EXISTS fastapi_sql_limiter" in create_table_sql
    increment_sql, arguments = pool.connection.fetches[0]
    assert "ON CONFLICT (bucket_key, window_start)" in increment_sql
    assert "request_count = buckets.request_count + 1" in increment_sql
    assert arguments == ("bucket", 100, 110)
    assert pool.acquire_timeouts == [5.0, 5.0]
    assert pool.connection.command_timeouts == [5.0, 5.0, 5.0]


def test_database_clock_increment_returns_window_metadata() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool)
    asyncio.run(storage.initialize())

    result = asyncio.run(storage.increment_window("bucket", 10))

    assert result.count == 2
    assert result.window_start == 100
    assert result.reset_at == 110
    assert result.retry_after == 9.25
    sql, arguments = pool.connection.fetches[-1]
    assert "statement_timestamp()" in sql
    assert "ON CONFLICT (bucket_key, window_start)" in sql
    assert "expires_at = EXCLUDED.expires_at" not in sql
    assert arguments == ("bucket", 10)


def test_cleanup_reports_deleted_rows() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool)
    asyncio.run(storage.initialize())

    deleted = asyncio.run(storage.cleanup(123))

    assert deleted == 3
    cleanup_sql, arguments = pool.connection.executions[-1]
    assert "FOR UPDATE SKIP LOCKED" in cleanup_sql
    assert "LIMIT $2" in cleanup_sql
    assert arguments == (123, 1_000, 5)


def test_cleanup_uses_database_time_and_validates_batch() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool)
    asyncio.run(storage.initialize())

    asyncio.run(storage.cleanup(batch_size=25))

    assert pool.connection.executions[-1][1] == (None, 25, 5)
    assert "statement_timestamp()) - $3" in pool.connection.executions[-1][0]
    with pytest.raises(ValueError):
        asyncio.run(storage.cleanup(batch_size=0))
    with pytest.raises(ValueError):
        asyncio.run(storage.cleanup(batch_size=100_001))


def test_schema_creation_can_be_separated_from_runtime_initialization() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool, create_schema=False)

    asyncio.run(storage.initialize())

    assert storage.initialized is True
    assert pool.connection.executions == []
    assert "CREATE TABLE IF NOT EXISTS" in storage.schema_statements[0]


def test_caller_owned_pool_is_not_closed() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool)
    asyncio.run(storage.initialize())

    asyncio.run(storage.close())

    assert pool.closed is False
    with pytest.raises(StorageNotInitializedError):
        asyncio.run(storage.increment("bucket", 100, 110))


def test_storage_must_be_initialized() -> None:
    storage = PostgresStorage("postgresql://localhost/example")

    with pytest.raises(StorageNotInitializedError):
        asyncio.run(storage.increment("bucket", 100, 110))


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"dsn": "   "},
        {"dsn": "postgresql://localhost/example", "pool": FakePool()},
        {"dsn": "postgresql://localhost/example", "table_name": "bad-name"},
        {"dsn": "postgresql://localhost/example", "min_pool_size": 0},
        {"dsn": "postgresql://localhost/example", "connect_timeout": 0},
        {"dsn": "postgresql://localhost/example", "acquire_timeout": True},
        {"dsn": "postgresql://localhost/example", "command_timeout": -1},
        {"dsn": "postgresql://localhost/example", "create_schema": "yes"},
        {
            "dsn": "postgresql://localhost/example",
            "min_pool_size": 2,
            "max_pool_size": 1,
        },
    ],
)
def test_storage_configuration_is_validated(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        PostgresStorage(**kwargs)


def test_cleanup_validates_cutoff_and_database_result() -> None:
    pool = FakePool()
    storage = PostgresStorage(pool=pool)
    asyncio.run(storage.initialize())

    with pytest.raises(ValueError, match="timestamp"):
        asyncio.run(storage.cleanup(expired_before=True))

    async def malformed_execute(
        sql: str, *args: Any, timeout: float | None = None
    ) -> str:
        return "unexpected"

    pool.connection.execute = malformed_execute  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="unexpected PostgreSQL DELETE result"):
        asyncio.run(storage.cleanup())


def test_schema_initialization_requires_a_pool() -> None:
    storage = PostgresStorage("postgresql://localhost/example")

    with pytest.raises(StorageNotInitializedError, match="no database pool"):
        asyncio.run(storage.initialize_schema())
