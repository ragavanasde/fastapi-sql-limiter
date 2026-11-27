# Architecture and API

## Request flow

The decorator preserves the endpoint signature and injects hidden `Request`
and `Response` parameters only when an endpoint does not declare them. FastAPI
can therefore still discover path/query/body parameters and dependencies.

The raw identity is bounded and hashed, then combined with either an explicit
namespace or an automatic method-and-route-template namespace.
`RateLimiter.check` additionally scopes every storage key by window duration,
so direct callers and decorators cannot mix policies whose windows begin at
the same epoch. It then calls
`PostgresStorage.increment_window`, which derives fixed-window and current time
inside the UPSERT. Count, reset epoch, and retry delay return without another
query. The request is allowed when `count <= limit`; rejected attempts remain
counted.

PostgreSQL conflict handling serializes increments for one bucket, preventing
lost updates across workers and hosts. Different identities and namespaces use
different rows. There is intentionally no local cache.

## Public API

- `RateLimiter(dsn, ...)` owns storage, or accepts `storage=`. Pool sizes,
  timeouts, schema creation, and an observer are configurable.
- `await limiter.init_db()` initializes the pool and optionally runs DDL.
- `await limiter.check(key, limit=, window=)` returns `RateLimitInfo`.
- `await limiter.cleanup(expired_before=None, batch_size=1000)` removes one
  batch, using database time when the cutoff is omitted.
- `await limiter.close()` closes only owned resources.
- `rate_limit(...)` protects a FastAPI endpoint.
- `PostgresStorage(pool=...)` reuses an asyncpg-compatible pool.
- `RateLimitExceeded` is 429; `RateLimiterUnavailable` is 503.
- `RateLimitEvent` is the optional observer payload.

Constructing a limiter still registers it as the process default unless
`set_as_default=False`, preserving the 0.2 API. Custom 0.2 storage adapters
that implement only `increment` retain an application-clock compatibility
path; the built-in PostgreSQL implementation always uses database time.

## Schema and query design

```sql
CREATE TABLE fastapi_sql_limiter (
    bucket_key TEXT NOT NULL,
    window_start BIGINT NOT NULL,
    request_count BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    PRIMARY KEY (bucket_key, window_start)
);
CREATE INDEX fastapi_sql_limiter_expires_idx
    ON fastapi_sql_limiter (expires_at);
```

The primary key drives uniqueness and the UPSERT. The expiry index supports
cleanup. No extension, trigger, sequence, background worker, or explicit
transaction is required: each check is one atomic statement.

Conflict updates change only `request_count`; expiry is immutable for a fixed
window. Avoiding a redundant indexed-column update permits PostgreSQL HOT
updates when page space allows and reduces index churn.

Default cleanup retains a grace period equal to the configured command timeout.
This prevents a pre-boundary increment that is still executing from having its
bucket removed at the exact boundary. Explicit cleanup cutoffs bypass the grace
and are intended for controlled administration and tests.

Windows are Unix-epoch aligned using PostgreSQL `statement_timestamp()`.
`X-RateLimit-Reset` is an integer UTC Unix epoch. `Retry-After` is emitted on
429, rounded up to at least one second. `X-RateLimit-*` fields are established
conventions, not standardized HTTP fields.

The algorithm is fixed-window, not sliding-window or token-bucket. Boundary
bursts are possible, and a single hot bucket is intentionally serialized.
The window duration is part of the bucket key, so an explicit namespace reused
by different window lengths cannot merge otherwise aligned counters.
