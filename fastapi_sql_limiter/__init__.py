"""PostgreSQL-backed rate limiting for FastAPI applications."""

from .exceptions import (
    RateLimiterError,
    RateLimiterNotConfiguredError,
    RateLimiterUnavailable,
    RateLimitExceeded,
    StorageNotInitializedError,
)
from .limiter import (
    RateLimiter,
    RateLimitEvent,
    RateLimitInfo,
    get_default_limiter,
    rate_limit,
    set_default_limiter,
)
from .storage import PostgresStorage

__version__ = "0.3.0"

__all__ = [
    "PostgresStorage",
    "RateLimitExceeded",
    "RateLimitEvent",
    "RateLimitInfo",
    "RateLimiter",
    "RateLimiterError",
    "RateLimiterNotConfiguredError",
    "RateLimiterUnavailable",
    "StorageNotInitializedError",
    "get_default_limiter",
    "rate_limit",
    "set_default_limiter",
]
