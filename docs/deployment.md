# Deployment and troubleshooting

## Least-privilege setup

Install `PostgresStorage.schema_statements` once with a migration or
administrator role, then use `create_schema=False`. For the default table:

```sql
GRANT USAGE ON SCHEMA public TO limiter_app;
GRANT SELECT, INSERT, UPDATE ON TABLE fastapi_sql_limiter TO limiter_app;
GRANT DELETE ON TABLE fastapi_sql_limiter TO limiter_cleanup;
```

If the application also performs cleanup, grant it `DELETE`. The table option
currently accepts a safe, unqualified identifier; a separately named schema is
not yet a public API feature.

## Dedicated local validation database

The release integration suite requires an isolated database and separate DDL
and runtime roles. On Windows, start an interactive password prompt; never put
the administrator password on the command line:

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\psql.exe' `
  -h 127.0.0.1 -p 5432 -U postgres -d postgres -W
```

At the `psql` prompt:

```sql
CREATE ROLE fastapi_sql_limiter_test_admin LOGIN;
\password fastapi_sql_limiter_test_admin
CREATE ROLE fastapi_sql_limiter_test_app LOGIN;
\password fastapi_sql_limiter_test_app
CREATE DATABASE fastapi_sql_limiter_test
    OWNER fastapi_sql_limiter_test_admin;
\q
```

Put both test-role passwords in the user's PostgreSQL password file at
`%APPDATA%\postgresql\pgpass.conf`, not in the repository:

```text
127.0.0.1:5432:fastapi_sql_limiter_test:fastapi_sql_limiter_test_admin:PASSWORD
127.0.0.1:5432:fastapi_sql_limiter_test:fastapi_sql_limiter_test_app:PASSWORD
```

Then use password-free DSNs in the current PowerShell process:

```powershell
$env:TEST_DATABASE_URL = `
  'postgresql://fastapi_sql_limiter_test_admin@127.0.0.1:5432/fastapi_sql_limiter_test'
$env:TEST_RUNTIME_DATABASE_URL = `
  'postgresql://fastapi_sql_limiter_test_app@127.0.0.1:5432/fastapi_sql_limiter_test'
python -m pytest -m integration -vv -rs
```

The suite creates only limiter test tables, grants the runtime role DML, and
verifies that the runtime role cannot create tables. Never point these variables
at a production or shared database.

## Pools, timeouts, and outages

Budget `max_pool_size` across every process and replica. Four workers on three
hosts with a maximum of ten can open 120 limiter connections. Sharing an
application pool reduces connection totals but makes limiter traffic compete
with business queries. Set acquisition and command timeouts to the service's
latency budget.

There is no automatic request retry. A response can be lost after PostgreSQL
commits, so retrying could double-count. Database and pool errors become a
sanitized 503 and never a 429 or an allowed request. This fail-closed policy
protects quotas but reduces availability while PostgreSQL is unhealthy.

## Identity and proxy safety

The default key is the TCP peer. Behind a proxy, prefer an authenticated user,
tenant, or API-key record ID. For IP limits, use forwarding headers only after
the immediate peer is verified as a trusted proxy and the proxy framework has
validated the chain. Never read arbitrary `X-Forwarded-For` directly.

High-cardinality identities create rows until cleanup. Avoid request-controlled
namespaces, bound identity sources, and never use raw credentials. SHA-256
digests of guessable values such as IP addresses are pseudonymous, not anonymous.

## Cleanup and table health

Call `cleanup(batch_size=N)` repeatedly until zero. Start around 1,000 and tune
from query latency and dead-tuple metrics. `SKIP LOCKED` lets cleaners avoid
waiting for the same rows. The default database-time cutoff retains a grace
equal to `command_timeout` so an in-flight old-window UPSERT cannot race exact
boundary deletion. Deletes create dead tuples: retain autovacuum and
monitor table/index size, `n_dead_tup`, and vacuum progress. Do not put
`VACUUM FULL` in an online cleanup path.

## Troubleshooting

- **Not initialized:** call `init_db()` in FastAPI lifespan before serving.
- **503:** inspect observer metrics, connectivity, permissions, pool pressure,
  and query latency; client responses deliberately omit internal details.
- **DDL permission failure:** install DDL administratively and disable startup DDL.
- **All clients share a quota:** the current identity is likely the proxy.
- **Unexpected sharing:** choose distinct namespaces; explicit equal namespaces
  intentionally share a policy.
- **Pool timeout:** reduce total worker pools, increase database capacity, or
  isolate limiter connections after measuring contention.
- **Database restart:** requests fail closed until asyncpg provides working
  connections; avoid unbounded retry loops.

All instances using the same database, table, namespace, rule, and identity
digest share a counter. Read replicas are unsuitable because checks are writes.
Multi-region synchronous enforcement inherits network latency and is outside
this package's intended lightweight deployment model.

Two unrelated applications with identical Python endpoint names, HTTP methods,
and route templates can derive the same automatic namespace. Use separate
tables or explicit application-prefixed namespaces when they share a database.
