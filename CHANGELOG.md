# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and releases use
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-11-27

### Added

- Database-clock fixed windows and reset/retry metadata in one UPSERT.
- Success response headers, sanitized 503 storage failures, optional observer
  events, configurable pool/command timeouts, and a 4096-byte identity bound.
- Bounded `SKIP LOCKED` cleanup and administrator-managed schema mode.
- FastAPI compatibility, distributed PostgreSQL concurrency, lifecycle,
  failure, security, and regression tests.
- PostgreSQL and Python benchmark harnesses plus architecture, deployment,
  benchmark, release, and advanced-example documentation.
- MIT licensing, public project metadata, release notes, and manual Trusted
  Publishing workflows for TestPyPI and PyPI.
- Real-database tests for window transitions, concurrent cleanup, caller-owned
  pools, pool/command timeouts, namespace isolation, outages, and least privilege.
- Strict mypy, branch coverage threshold, dependency audit, wheel-install
  verification, Python 3.11–3.15, and PostgreSQL 15/19 CI jobs.

### Changed

- Automatic namespaces now include HTTP method and route template, preventing
  collisions when one callable is mounted at several routes.
- `RateLimiter.check` scopes storage keys by window duration, preventing direct
  callers and endpoint namespaces from mixing policies at aligned boundaries.
- PostgreSQL cleanup uses database time by default and deletes bounded batches.
- Hot-path conflicts update only the counter, avoiding redundant expiry-index
  writes and enabling PostgreSQL HOT updates when page space permits.
- The PostgreSQL benchmark now performs warm-ups and repeated runs, samples
  pool utilization, and captures analyzed increment and cleanup plans.
- PostgreSQL integration tests and benchmark runs now use isolated,
  invocation-specific tables that are removed automatically.
- Supported Python versions are now 3.11–3.15; 3.8–3.10 are end-of-life.

### Fixed

- Removed persistent PostgreSQL state leakage between integration-test and
  benchmark executions.
- Kept exact fixed-window concurrency assertions away from wall-clock window
  boundaries without changing rate limits or production behavior.

### Security

- Infrastructure errors no longer become ambiguous generic server failures;
  endpoint clients receive a sanitized fail-closed 503.
- Identity size, database acquisition duration, and command duration are bounded.
- Rule values are bounded to PostgreSQL `BIGINT` rather than failing inside SQL.
- Documentation clarifies proxy spoofing and the privacy limits of plain SHA-256.

## [0.2.0] - 2026-11-27

### Added

- Atomic PostgreSQL fixed-window counters backed by `asyncpg`.
- FastAPI endpoint decorator with direct-client and custom-key support.
- HTTP 429 retry metadata, explicit lifecycle APIs, cleanup, and pool injection.
- Unit, API, storage, packaging, and public-API tests.
- CI, contribution guidance, and a security policy.

### Changed

- Redis is no longer installed; PostgreSQL is the package's only backend.
- Examples use FastAPI lifespan management rather than deprecated events.
- Package version is now `0.2.0` because `0.1.0` shipped without a usable API.

### Fixed

- Added the missing `__init__.py`, limiter module, exception implementation,
  and valid package exports.

## [0.1.0] - 2026-06-26

- Initial incomplete project skeleton.
