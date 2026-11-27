"""Exceptions raised by :mod:`fastapi_sql_limiter`."""

import math

from fastapi import HTTPException, status


class RateLimiterError(RuntimeError):
    """Base class for package-specific runtime errors."""


class RateLimiterNotConfiguredError(RateLimiterError):
    """Raised when a decorator has no limiter instance to use."""


class StorageNotInitializedError(RateLimiterError):
    """Raised when rate-limit storage is used before initialization."""


class RateLimiterUnavailable(HTTPException):
    """HTTP 503 raised when quota storage cannot enforce a limit safely."""

    def __init__(self, detail: str = "Rate limiting service unavailable") -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=detail,
        )


class RateLimitExceeded(HTTPException):
    """HTTP 429 response with standard retry and rate-limit metadata."""

    def __init__(
        self,
        *,
        limit: int,
        reset_at: int,
        retry_after: float,
        detail: str = "Rate limit exceeded",
    ) -> None:
        retry_after_seconds = max(1, math.ceil(retry_after))
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={
                "Retry-After": str(retry_after_seconds),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset_at),
            },
        )
