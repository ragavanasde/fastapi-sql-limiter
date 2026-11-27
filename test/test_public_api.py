import fastapi_sql_limiter


def test_public_api_is_importable() -> None:
    expected = {
        "PostgresStorage",
        "RateLimitExceeded",
        "RateLimitInfo",
        "RateLimiter",
        "rate_limit",
    }

    assert expected.issubset(set(fastapi_sql_limiter.__all__))
    for name in expected:
        assert getattr(fastapi_sql_limiter, name) is not None
    assert fastapi_sql_limiter.__version__ == "0.3.0"


def test_legacy_exception_module_remains_importable() -> None:
    from fastapi_sql_limiter.exception import RateLimitExceeded

    assert RateLimitExceeded is fastapi_sql_limiter.RateLimitExceeded


def test_legacy_misspelled_initializer_remains_importable() -> None:
    from fastapi_sql_limiter import _init_

    assert _init_.RateLimiter is fastapi_sql_limiter.RateLimiter
    assert _init_.__version__ == fastapi_sql_limiter.__version__
