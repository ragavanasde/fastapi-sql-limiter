# Contributing

Thank you for improving `fastapi-sql-limiter`.

## Local setup

Use a supported Python version and create a fresh virtual environment; do not
reuse an environment committed or copied from another machine.

```console
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"  # Windows
```

On POSIX systems, use `.venv/bin/python` instead.

## Checks

Run these before submitting a change:

```console
python -m pytest
python -m coverage run -m pytest
python -m coverage report
ruff check .
python -m mypy
python -m pip_audit
python -m build
python -m twine check dist/*
```

Tests must not require a developer's production database. Storage behavior
should be tested with an isolated PostgreSQL service or an explicit fake.
Set `TEST_DATABASE_URL` to a dedicated test database to run integration tests.
Database benchmarks have an additional test-database name guard; see
`docs/benchmarks.md`.

## Changes

- Keep public APIs backward compatible where practical.
- Add regression tests for bug fixes and user-visible behavior.
- Update the README and changelog when behavior changes.
- Never commit credentials, database URLs, virtual environments, or build
  artifacts.
