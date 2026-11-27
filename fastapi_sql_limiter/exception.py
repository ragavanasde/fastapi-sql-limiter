"""Backward-compatible exception imports.

Use :mod:`fastapi_sql_limiter.exceptions` for new code.
"""

from .exceptions import (
    RateLimiterError,
    RateLimiterNotConfiguredError,
    RateLimiterUnavailable,
    RateLimitExceeded,
    StorageNotInitializedError,
)

__all__ = [
    "RateLimitExceeded",
    "RateLimiterError",
    "RateLimiterNotConfiguredError",
    "RateLimiterUnavailable",
    "StorageNotInitializedError",
]
