# fastapi-sql-limiter

`fastapi-sql-limiter` is a lightweight, PostgreSQL-backed fixed-window rate
limiter for FastAPI. It gives every application process the same atomic request
counter, so limits remain consistent across workers and hosts without adding
Redis to a PostgreSQL-based stack.

**Distributed FastAPI rate limiting using PostgreSQL. No Redis required.**

The package is intended for FastAPI services that already operate PostgreSQL
and need straightforward endpoint throttling rather than a full API gateway.

Project links: [source](https://github.com/ragavanasde/fastapi-sql-limiter),
[documentation](https://github.com/ragavanasde/fastapi-sql-limiter/tree/main/docs),
[issues](https://github.com/ragavanasde/fastapi-sql-limiter/issues), and
[changelog](CHANGELOG.md).

## Features

- Atomic distributed counters using one PostgreSQL UPSERT and database-clock
  window calculation per request.
- Async `asyncpg` connection pooling or integration with a caller-owned pool.
- Per-client, per-user, per-tenant, or per-API-key limits.
- HTTP 429 responses with standard `Retry-After`; successful and rejected
  responses include conventional `X-RateLimit-*` metadata.
- Explicit startup, shutdown, and expired-bucket cleanup APIs.
- Hashed identities in storage and no implicit trust of proxy headers.
- Sanitized HTTP 503 fail-closed behavior for storage failures.
- Bounded concurrent cleanup, configurable timeouts, and optional observers.
- Typed public API with no Redis dependency.

## Requirements

- Python 3.11 or newer (CI covers 3.11–3.15).
- FastAPI 0.100 or newer and asyncpg 0.28 or newer.
- A supported PostgreSQL release (CI covers PostgreSQL 15 and 19).

## Installation

Install the current source checkout with:

```console
python -m pip install .
```

After a release is published to PyPI, the package can be installed with:

```console
python -m pip install fastapi-sql-limiter
```

For development tools, use `python -m pip install -e ".[dev]"` in a fresh
virtual environment.

## Quick start

Store the connection string in an environment variable rather than source
control:

```python
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi_sql_limiter import RateLimiter, rate_limit

limiter = RateLimiter(
    dsn=os.environ["DATABASE_URL"],
    set_as_default=False,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await limiter.init_db()
    yield
    await limiter.close()


app = FastAPI(lifespan=lifespan)


@app.get("/items")
@rate_limit(limit=5, window=60, limiter=limiter)
async def read_items():
    return {"items": ["one", "two"]}
```

The sixth request from the same direct client within a fixed 60-second window
returns `429 Too Many Requests`. The decorator must remain below the FastAPI
route decorator, as shown above.

For compatibility with the original `0.1.0` example, constructing a limiter
sets it as the process default, so `@rate_limit(limit=5, window=60)` also works.
Passing `limiter=` explicitly is recommended when a process can host more than
one FastAPI application or storage configuration.

## Choosing a request identity

The default key is the direct network peer IP (`request.client.host`). It does
not use `X-Forwarded-For`, because trusting that header without a correctly
configured proxy lets clients evade limits.

Authenticated services should normally limit a stable internal identity:

```python
from fastapi import HTTPException, Request


def authenticated_account(request: Request) -> str:
    account_id = getattr(request.state, "account_id", None)
    if account_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return str(account_id)


@app.get("/reports")
@rate_limit(
    limit=20,
    window=60,
    limiter=limiter,
    key_func=authenticated_account,
    namespace="reports",
)
async def reports():
    return {"status": "ready"}
```

Key functions may be synchronous or asynchronous and must return a non-empty
string of at most 4096 UTF-8 bytes. Identities are SHA-256 hashed before they
enter PostgreSQL. Hashing a low-entropy value such as an IP address is
pseudonymization, not anonymization: it may remain guessable. Never return a
raw API key; use its internal record ID or an application-side keyed digest.
A namespace separates independent policies; by default it includes the
endpoint, HTTP method, and FastAPI route template.
Separate applications that reuse the same database should use different table
names or explicit application-prefixed namespaces; identical code, methods,
and route templates intentionally produce identical automatic namespaces.

## Existing asyncpg pool

Applications that already manage a pool can share it:

```python
from fastapi_sql_limiter import PostgresStorage, RateLimiter

storage = PostgresStorage(pool=application_pool)
limiter = RateLimiter(storage=storage, set_as_default=False)
await limiter.init_db()
```

`limiter.close()` never closes a caller-owned pool, but it does mark the
limiter storage closed. Call `init_db()` again before reuse.

## Direct checks and cleanup

The lower-level API can enforce limits outside a route decorator:

```python
result = await limiter.check("jobs:tenant-42", limit=100, window=60)
if not result.allowed:
    print(result.retry_after)
```

Expired buckets do not affect correctness, but they consume table space.
Schedule cleanup at an interval appropriate for the service:

```python
deleted_rows = await limiter.cleanup()
```

Cleanup deletes at most 1,000 rows by default. Use `batch_size=`, loop until it
returns zero, and keep PostgreSQL autovacuum enabled. Concurrent cleaners use
`FOR UPDATE SKIP LOCKED` rather than waiting on the same rows.

## Production schema and failures

Production applications should install `PostgresStorage.schema_statements`
with an administrative role, then construct the limiter with
`create_schema=False`. The runtime role needs `SELECT`, `INSERT`, and `UPDATE`;
only the cleanup role needs `DELETE`. Connection creation, pool acquisition,
and commands have configurable timeouts.

Database failures do not silently disable protection. Decorated requests get
a sanitized `503 Rate limiting service unavailable`; quota violations alone
use 429. Checks are not automatically retried because a lost database response
can leave an already-committed increment.

Pass a sync or async `observer(event)` to `RateLimiter` for allowed, rejected,
and database-error counts and latency. Events omit identities and error text,
and observer failures cannot change enforcement.

## API reference

- `RateLimiter(dsn, ...)`: owns PostgreSQL storage and optionally registers as
  the default limiter.
- `RateLimiter.init_db()`: creates the pool, table, and expiry index.
- `RateLimiter.check(key, limit=, window=)`: returns `RateLimitInfo`.
- `RateLimiter.cleanup(expired_before=None, batch_size=1000)`: deletes one
  bounded batch.
- `RateLimiter.close()`: releases owned database resources.
- `rate_limit(limit=, window=, limiter=, key_func=, namespace=)`: decorates a
  FastAPI endpoint.
- `PostgresStorage(pool=...)`: adapts an existing asyncpg-compatible pool.
- `RateLimitExceeded`: the HTTP 429 exception raised by the decorator.
- `RateLimiterUnavailable`: the sanitized HTTP 503 exception.
- `RateLimitEvent`: the optional observer payload.

## How it works

Each request maps to `(namespace, hashed identity, fixed window)`. The window,
reset time, and retry delay use PostgreSQL `statement_timestamp()` in the same
statement as `INSERT ... ON CONFLICT DO UPDATE ... RETURNING`. The request is
accepted while the returned count is at most the configured limit. This avoids
lost updates, process-local races, application clock drift, and extra queries.

## Troubleshooting

- **`storage is not initialized`**: call `await limiter.init_db()` in FastAPI's
  lifespan before serving requests.
- **Database permission error at startup**: create the table once with a role
  allowed to run DDL or grant the application role the required schema access.
- **Every request has the proxy IP**: use an authenticated identity or a custom
  key function that reads forwarding headers only from a trusted proxy setup.
- **Unexpectedly shared limits**: pass distinct `namespace=` values or explicit
  limiter instances.
- **Database outage**: decorated checks return sanitized 503 responses. The
  package intentionally does not fail open and silently remove protection.

## Known limitations

- Fixed windows can permit a burst around a window boundary.
- Every check performs a database round trip; extremely high-volume public APIs
  may be better served by a gateway or an in-memory distributed store.
- Cleanup must be scheduled by the application or database operator.
- Every protected request performs a PostgreSQL write; a hot identity is
  serialized at one row.
- Multiple simultaneous policies are deferred because partial counter updates
  and atomic rejection semantics require additional design work.
- Real PostgreSQL tests exist and run in CI, but require `TEST_DATABASE_URL`
  locally.

## Development and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for local checks and
[SECURITY.md](SECURITY.md) for vulnerability reporting and operational advice.
Release changes are recorded in [CHANGELOG.md](CHANGELOG.md).

Operational details are in [deployment](docs/deployment.md), architecture and
API semantics in [architecture](docs/architecture.md), reproducible performance
work in [benchmarks](docs/benchmarks.md), and release steps in
[releasing](docs/releasing.md).

## License

Copyright (c) 2026 Ragavan. This project is distributed under the
[MIT License](LICENSE).
