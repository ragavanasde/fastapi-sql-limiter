"""Legacy misspelled initializer retained for source-archive compatibility."""

from . import RateLimiter, RateLimitExceeded, __version__, rate_limit

__all__ = ["RateLimiter", "rate_limit", "RateLimitExceeded", "__version__"]
