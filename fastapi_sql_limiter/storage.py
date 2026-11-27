"""Atomic PostgreSQL storage for fixed-window rate limits."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from .exceptions import StorageNotInitializedError

_VALID_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,47}$")


@dataclass(frozen=True, slots=True)
class StorageWindow:
    """Database-derived state for one fixed-window increment."""

    count: int
    window_start: int
    reset_at: int
    retry_after: float


class PostgresStorage:
    """Persist rate-limit counters in PostgreSQL using atomic upserts.

    A pre-existing asyncpg-compatible pool may be supplied for applications
    that centrally manage database connections. Pools passed by the caller are
    never closed by this class.
    """

    def __init__(
        self,
        dsn: str | None = None,
        *,
        pool: Any | None = None,
        table_name: str = "fastapi_sql_limiter",
        min_pool_size: int = 1,
        max_pool_size: int = 10,
        connect_timeout: float = 10.0,
        acquire_timeout: float = 5.0,
        command_timeout: float = 5.0,
        create_schema: bool = True,
    ) -> None:
        if pool is None and (not isinstance(dsn, str) or not dsn.strip()):
            raise ValueError("dsn is required when pool is not provided")
        if dsn is not None and pool is not None:
            raise ValueError("provide either dsn or pool, not both")
        if not _VALID_IDENTIFIER.fullmatch(table_name):
            raise ValueError(
                "table_name must be a PostgreSQL identifier of at most 48 characters"
            )
        if isinstance(min_pool_size, bool) or min_pool_size < 1:
            raise ValueError("min_pool_size must be at least 1")
        if isinstance(max_pool_size, bool) or max_pool_size < min_pool_size:
            raise ValueError(
                "max_pool_size must be greater than or equal to min_pool_size"
            )
        self._validate_timeout("connect_timeout", connect_timeout)
        self._validate_timeout("acquire_timeout", acquire_timeout)
        self._validate_timeout("command_timeout", command_timeout)
        if not isinstance(create_schema, bool):
            raise ValueError("create_schema must be a boolean")

        self._dsn = dsn
        self._pool = pool
        self._initialized = False
        self._owns_pool = pool is None
        self._table_name = table_name
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._connect_timeout = connect_timeout
        self._acquire_timeout = acquire_timeout
        self._command_timeout = command_timeout
        self._create_schema = create_schema

    @property
    def initialized(self) -> bool:
        """Whether the storage connection lifecycle has been initialized."""

        return self._initialized

    @property
    def schema_statements(self) -> tuple[str, str]:
        """Return idempotent DDL for administrator-managed schema setup."""

        return self._create_table_sql, self._create_expiry_index_sql

    async def initialize(self) -> None:
        """Create the pool and optionally ensure the schema exists."""

        if self._pool is None:
            try:
                import asyncpg  # type: ignore[import-untyped]
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError(
                    "asyncpg is required to use PostgreSQL storage; install "
                    "the package with its runtime dependencies"
                ) from exc

            self._pool = await asyncpg.create_pool(
                dsn=self._dsn,
                min_size=self._min_pool_size,
                max_size=self._max_pool_size,
                timeout=self._connect_timeout,
                command_timeout=self._command_timeout,
            )

        try:
            if self._create_schema:
                await self.initialize_schema()
            self._initialized = True
        except BaseException:
            if self._owns_pool and self._pool is not None:
                await self._pool.close()
                self._pool = None
            raise

    async def initialize_schema(self) -> None:
        """Execute idempotent schema DDL using the configured pool."""

        pool = self._pool
        if pool is None:
            raise StorageNotInitializedError(
                "no database pool is available; call initialize() first"
            )
        async with pool.acquire(timeout=self._acquire_timeout) as connection:
            for statement in self.schema_statements:
                await connection.execute(statement, timeout=self._command_timeout)

    async def increment_window(self, key: str, window: int) -> StorageWindow:
        """Atomically increment a database-clock-derived fixed window."""

        pool = self._require_pool()
        async with pool.acquire(timeout=self._acquire_timeout) as connection:
            record = await connection.fetchrow(
                self._increment_window_sql,
                key,
                window,
                timeout=self._command_timeout,
            )
        if record is None:  # pragma: no cover - PostgreSQL always returns one row
            raise RuntimeError("PostgreSQL increment returned no row")
        return StorageWindow(
            count=int(record["request_count"]),
            window_start=int(record["window_start"]),
            reset_at=int(record["expires_at"]),
            retry_after=float(record["retry_after"]),
        )

    async def increment(
        self,
        key: str,
        window_start: int,
        expires_at: int,
    ) -> int:
        """Atomically increment an explicit bucket.

        Retained for compatibility. New enforcement should use
        :meth:`increment_window` so all workers use database time.
        """

        pool = self._require_pool()
        async with pool.acquire(timeout=self._acquire_timeout) as connection:
            count = await connection.fetchval(
                self._increment_sql,
                key,
                window_start,
                expires_at,
                timeout=self._command_timeout,
            )
        return int(count)

    async def cleanup(
        self,
        expired_before: int | None = None,
        *,
        batch_size: int = 1_000,
    ) -> int:
        """Delete one bounded batch of expired buckets.

        PostgreSQL time is used when ``expired_before`` is omitted. Concurrent
        cleanup workers skip locked rows rather than blocking one another.
        """

        if isinstance(batch_size, bool) or not isinstance(batch_size, int):
            raise ValueError("batch_size must be a positive integer")
        if batch_size < 1 or batch_size > 100_000:
            raise ValueError("batch_size must be between 1 and 100000")
        if expired_before is not None and (
            isinstance(expired_before, bool) or not isinstance(expired_before, int)
        ):
            raise ValueError("expired_before must be an integer timestamp or None")

        pool = self._require_pool()
        async with pool.acquire(timeout=self._acquire_timeout) as connection:
            result = await connection.execute(
                self._cleanup_sql,
                expired_before,
                batch_size,
                math.ceil(self._command_timeout),
                timeout=self._command_timeout,
            )
        try:
            return int(result.rsplit(" ", 1)[-1])
        except (AttributeError, ValueError) as exc:
            message = f"unexpected PostgreSQL DELETE result: {result!r}"
            raise RuntimeError(message) from exc

    async def close(self) -> None:
        """Close an internally owned pool; caller-owned pools remain open."""

        self._initialized = False
        if self._pool is not None and self._owns_pool:
            pool = self._pool
            self._pool = None
            await pool.close()

    def _require_pool(self) -> Any:
        if self._pool is None or not self._initialized:
            raise StorageNotInitializedError(
                "storage is not initialized; call await limiter.init_db() first"
            )
        return self._pool

    @staticmethod
    def _validate_timeout(name: str, value: float) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{name} must be a positive number")

    @property
    def _create_table_sql(self) -> str:
        return f"""
            CREATE TABLE IF NOT EXISTS {self._table_name} (
                bucket_key TEXT NOT NULL,
                window_start BIGINT NOT NULL,
                request_count BIGINT NOT NULL,
                expires_at BIGINT NOT NULL,
                PRIMARY KEY (bucket_key, window_start)
            )
        """

    @property
    def _create_expiry_index_sql(self) -> str:
        return (
            f"CREATE INDEX IF NOT EXISTS {self._table_name}_expires_idx "
            f"ON {self._table_name} (expires_at)"
        )

    @property
    def _increment_sql(self) -> str:
        return f"""
            INSERT INTO {self._table_name} AS buckets
                (bucket_key, window_start, request_count, expires_at)
            VALUES ($1, $2, 1, $3)
            ON CONFLICT (bucket_key, window_start)
            DO UPDATE SET
                request_count = buckets.request_count + 1,
                expires_at = EXCLUDED.expires_at
            RETURNING request_count
        """

    @property
    def _increment_window_sql(self) -> str:
        return f"""
            WITH timing AS (
                SELECT
                    floor(
                        extract(epoch FROM statement_timestamp())
                        / $2::double precision
                    )::bigint * $2::bigint AS window_start,
                    extract(epoch FROM statement_timestamp()) AS now_epoch
            ), incremented AS (
                INSERT INTO {self._table_name} AS buckets
                    (bucket_key, window_start, request_count, expires_at)
                SELECT $1, window_start, 1, window_start + $2::bigint
                FROM timing
                ON CONFLICT (bucket_key, window_start)
                DO UPDATE SET
                    request_count = buckets.request_count + 1
                RETURNING request_count, window_start, expires_at
            )
            SELECT
                incremented.request_count,
                incremented.window_start,
                incremented.expires_at,
                greatest(incremented.expires_at - timing.now_epoch, 0)::float8
                    AS retry_after
            FROM incremented CROSS JOIN timing
        """

    @property
    def _cleanup_sql(self) -> str:
        return f"""
            WITH expired AS (
                SELECT ctid
                FROM {self._table_name}
                WHERE expires_at <= coalesce(
                    $1::bigint,
                    floor(
                        extract(epoch FROM statement_timestamp()) - $3::bigint
                    )::bigint
                )
                ORDER BY expires_at
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            DELETE FROM {self._table_name} AS buckets
            USING expired
            WHERE buckets.ctid = expired.ctid
        """
