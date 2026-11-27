# Release process

## Preconditions

1. Confirm repository, documentation, issue tracker, maintainer, and private
   vulnerability reporting are configured for
   `ragavanasde/fastapi-sql-limiter`.
2. Recheck the name on PyPI and TestPyPI immediately before publication.
3. Confirm PostgreSQL 15/19 and Python 3.11–3.15 CI jobs pass remotely.
4. Review changelog, version, distributions, dependency audit, and secrets.

## Verification

```console
ruff check .
python -m mypy
python -m coverage run -m pytest
python -m coverage report
python -m pip_audit
python -m build
python -m twine check dist/*
```

Install the wheel into a new virtual environment and import it without the
source tree on `sys.path`.

## Trusted publishing

Prefer PyPI Trusted Publishing over a long-lived token. Configure pending
publishers with these exact values:

| Index | Owner | Repository | Workflow | Environment |
| --- | --- | --- | --- | --- |
| TestPyPI | `ragavanasde` | `fastapi-sql-limiter` | `publish-testpypi.yml` | `testpypi` |
| PyPI | `ragavanasde` | `fastapi-sql-limiter` | `publish-pypi.yml` | `pypi` |

Both workflows are manual, build in an unprivileged job, pass artifacts to a
protected publishing environment, and grant `id-token: write` only to the
publishing job. Configure required reviewers on both GitHub environments and
publish to TestPyPI first.

Never commit PyPI credentials. Running either publishing workflow is a release
decision and requires explicit maintainer authorization.
