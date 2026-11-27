import asyncio
from typing import Dict, Optional, Tuple

import pytest
from fastapi import FastAPI, Request
from fastapi import Response as FastAPIResponse
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient, Response

from fastapi_sql_limiter import (
    RateLimiter,
    RateLimitEvent,
    StorageNotInitializedError,
    rate_limit,
    set_default_limiter,
)


class MemoryStorage:
    def __init__(self) -> None:
        self.counts: Dict[Tuple[str, int], int] = {}
        self.initialized = False
        self.closed = False

    async def initialize(self) -> None:
        self.initialized = True

    async def increment(
        self, key: str, window_start: int, expires_at: int
    ) -> int:
        if not self.initialized:
            raise StorageNotInitializedError("not initialized")
        bucket = (key, window_start)
        self.counts[bucket] = self.counts.get(bucket, 0) + 1
        return self.counts[bucket]

    async def cleanup(self, expired_before: Optional[int] = None) -> int:
        return 0

    async def close(self) -> None:
        self.closed = True


def initialized_limiter(*, clock=lambda: 100.0) -> RateLimiter:
    limiter = RateLimiter(storage=MemoryStorage(), clock=clock)
    asyncio.run(limiter.init_db())
    return limiter


def test_check_enforces_limit_and_resets_on_next_window() -> None:
    now = [100.0]
    limiter = initialized_limiter(clock=lambda: now[0])

    first = asyncio.run(limiter.check("user-1", limit=2, window=10))
    second = asyncio.run(limiter.check("user-1", limit=2, window=10))
    rejected = asyncio.run(limiter.check("user-1", limit=2, window=10))

    assert first.allowed is True
    assert first.remaining == 1
    assert second.allowed is True
    assert second.remaining == 0
    assert rejected.allowed is False
    assert rejected.reset_at == 110
    assert rejected.retry_after == 10.0

    now[0] = 110.0
    reset = asyncio.run(limiter.check("user-1", limit=2, window=10))
    assert reset.allowed is True
    assert reset.remaining == 1


def test_check_isolates_the_same_key_across_window_durations() -> None:
    limiter = initialized_limiter()

    minute = asyncio.run(limiter.check("shared", limit=1, window=60))
    hour = asyncio.run(limiter.check("shared", limit=1, window=3_600))

    assert minute.allowed is True
    assert hour.allowed is True
    assert asyncio.run(
        limiter.check("shared", limit=1, window=60)
    ).allowed is False
    assert asyncio.run(
        limiter.check("shared", limit=1, window=3_600)
    ).allowed is False


def test_check_requires_initialized_storage() -> None:
    limiter = RateLimiter(storage=MemoryStorage())

    with pytest.raises(StorageNotInitializedError):
        asyncio.run(limiter.check("user-1", limit=1, window=10))


@pytest.mark.parametrize(
    ("limit", "window"),
    [
        (0, 1),
        (-1, 1),
        (True, 1),
        (1, 0),
        (1, -1),
        (1, True),
        (1.5, 1),
        (2**63, 1),
        (1, 2**63),
    ],
)
def test_invalid_rules_fail_early(limit: object, window: object) -> None:
    with pytest.raises(ValueError):
        rate_limit(limit=limit, window=window)  # type: ignore[arg-type]


@pytest.mark.parametrize("namespace", ["", "   ", "x" * 401])
def test_invalid_namespaces_fail_early(namespace: str) -> None:
    with pytest.raises(ValueError):
        rate_limit(limit=1, window=1, namespace=namespace)


@pytest.mark.parametrize("key", ["", "   ", None, "x" * 513])
def test_invalid_storage_keys_are_rejected(key: object) -> None:
    limiter = initialized_limiter()

    with pytest.raises(ValueError):
        asyncio.run(limiter.check(key, limit=1, window=1))  # type: ignore[arg-type]


def test_decorator_injects_request_and_returns_429_headers() -> None:
    limiter = initialized_limiter()
    app = FastAPI()

    @app.get("/")
    @rate_limit(limit=2, window=10, limiter=limiter)
    async def root() -> dict:
        return {"message": "ok"}

    async def make_requests() -> Response:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await client.get("/")
            second = await client.get("/")
            assert first.status_code == 200
            assert first.headers["x-ratelimit-limit"] == "2"
            assert first.headers["x-ratelimit-remaining"] == "1"
            assert first.headers["x-ratelimit-reset"] == "110"
            assert second.status_code == 200
            assert second.headers["x-ratelimit-remaining"] == "0"
            return await client.get("/")

    response = asyncio.run(make_requests())

    assert response.status_code == 429
    assert response.json() == {"detail": "Rate limit exceeded"}
    assert response.headers["retry-after"] == "10"
    assert response.headers["x-ratelimit-limit"] == "2"
    assert response.headers["x-ratelimit-remaining"] == "0"
    assert response.headers["x-ratelimit-reset"] == "110"


def test_decorator_preserves_an_explicit_request_parameter() -> None:
    limiter = initialized_limiter()
    app = FastAPI()

    @app.get("/")
    @rate_limit(limit=1, window=10, limiter=limiter)
    async def root(request: Request) -> dict:
        return {"limited": request.state.rate_limit.allowed}

    async def make_request() -> Response:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get("/")

    response = asyncio.run(make_request())

    assert response.status_code == 200
    assert response.json() == {"limited": True}


def test_decorator_supports_sync_endpoints_and_async_key_functions() -> None:
    limiter = initialized_limiter()
    app = FastAPI()

    async def key_from_header(request: Request) -> str:
        return request.headers["X-Account-ID"]

    @app.get("/")
    @rate_limit(limit=1, window=10, limiter=limiter, key_func=key_from_header)
    def root() -> dict:
        return {"message": "ok"}

    async def make_requests() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (
                await client.get("/", headers={"X-Account-ID": "a"})
            ).status_code == 200
            assert (
                await client.get("/", headers={"X-Account-ID": "a"})
            ).status_code == 429
            assert (
                await client.get("/", headers={"X-Account-ID": "b"})
            ).status_code == 200

    asyncio.run(make_requests())


def test_implicit_default_limiter_remains_backward_compatible() -> None:
    initialized_limiter()
    app = FastAPI()

    @app.get("/")
    @rate_limit(limit=1, window=10)
    async def root() -> dict:
        return {"message": "ok"}

    async def make_requests() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/")).status_code == 200
            assert (await client.get("/")).status_code == 429

    asyncio.run(make_requests())

    set_default_limiter(None)


def test_close_delegates_to_storage() -> None:
    storage = MemoryStorage()
    limiter = RateLimiter(storage=storage)
    asyncio.run(limiter.init_db())

    asyncio.run(limiter.close())

    assert storage.closed is True


def test_observer_receives_results_and_cannot_break_enforcement() -> None:
    events: list[RateLimitEvent] = []

    def observer(event: RateLimitEvent) -> None:
        events.append(event)
        raise RuntimeError("monitoring failure")

    storage = MemoryStorage()
    limiter = RateLimiter(storage=storage, clock=lambda: 100.0, observer=observer)
    asyncio.run(limiter.init_db())

    result = asyncio.run(limiter.check("user", limit=1, window=10))

    assert result.allowed is True
    assert events[0].outcome == "allowed"
    assert events[0].remaining == 0
    assert events[0].elapsed_seconds >= 0


def test_custom_identity_size_is_bounded() -> None:
    limiter = initialized_limiter()
    app = FastAPI()

    @app.get("/")
    @rate_limit(
        limit=1,
        window=10,
        limiter=limiter,
        key_func=lambda request: "x" * 4_097,
    )
    async def root() -> dict:
        return {"message": "ok"}

    async def make_request() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=True),
            base_url="http://test",
        ) as client:
            with pytest.raises(ValueError, match="4096"):
                await client.get("/")

    asyncio.run(make_request())


def test_database_failure_is_a_sanitized_503() -> None:
    class FailingStorage(MemoryStorage):
        async def increment(
            self, key: str, window_start: int, expires_at: int
        ) -> int:
            raise ConnectionError("database host and secret details")

    limiter = RateLimiter(storage=FailingStorage(), clock=lambda: 100.0)
    asyncio.run(limiter.init_db())
    app = FastAPI()

    @app.get("/")
    @rate_limit(limit=1, window=10, limiter=limiter)
    async def root() -> dict:
        return {"message": "ok"}

    async def make_request() -> Response:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get("/")

    response = asyncio.run(make_request())
    assert response.status_code == 503
    assert response.json() == {"detail": "Rate limiting service unavailable"}
    assert "secret" not in response.text


def test_async_observer_receives_database_errors() -> None:
    events: list[RateLimitEvent] = []

    class FailingStorage(MemoryStorage):
        async def increment(
            self, key: str, window_start: int, expires_at: int
        ) -> int:
            raise ConnectionError("unavailable")

    async def observer(event: RateLimitEvent) -> None:
        events.append(event)

    limiter = RateLimiter(
        storage=FailingStorage(),
        clock=lambda: 100.0,
        observer=observer,
    )
    asyncio.run(limiter.init_db())

    with pytest.raises(ConnectionError):
        asyncio.run(limiter.check("user", limit=1, window=10))

    assert events[0].outcome == "error"
    assert events[0].remaining is None
    assert events[0].error_type == "ConnectionError"


def test_request_cancellation_is_not_converted_or_suppressed() -> None:
    events: list[RateLimitEvent] = []

    class CancelledStorage(MemoryStorage):
        async def increment(
            self, key: str, window_start: int, expires_at: int
        ) -> int:
            raise asyncio.CancelledError

    limiter = RateLimiter(
        storage=CancelledStorage(),
        observer=events.append,
        set_as_default=False,
    )
    asyncio.run(limiter.init_db())

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(limiter.check("user", limit=1, window=10))

    assert events == []


def test_context_manager_and_legacy_cleanup_adapter() -> None:
    storage = MemoryStorage()

    async def exercise() -> None:
        async with RateLimiter(storage=storage, set_as_default=False) as limiter:
            assert storage.initialized is True
            assert await limiter.cleanup(123, batch_size=5) == 0

    asyncio.run(exercise())
    assert storage.closed is True


def test_explicit_response_parameter_and_long_automatic_namespace() -> None:
    limiter = initialized_limiter()
    app = FastAPI()

    async def endpoint(
        request: Request,
        response: FastAPIResponse,
    ) -> JSONResponse:
        assert request.state.rate_limit.allowed
        response.headers["X-Endpoint"] = "injected"
        return JSONResponse({"ok": True})

    endpoint.__module__ = "m" * 401
    app.get("/")(
        rate_limit(limit=1, window=10, limiter=limiter)(endpoint)
    )

    async def make_request() -> Response:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get("/")

    response = asyncio.run(make_request())
    assert response.status_code == 200
    assert response.headers["x-ratelimit-limit"] == "1"


def test_invalid_identity_result_is_rejected() -> None:
    limiter = initialized_limiter()
    app = FastAPI()

    @app.get("/")
    @rate_limit(limit=1, window=10, limiter=limiter, key_func=lambda request: "")
    async def root() -> dict:
        return {"ok": True}

    async def make_request() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=True),
            base_url="http://test",
        ) as client:
            with pytest.raises(ValueError, match="non-empty"):
                await client.get("/")

    asyncio.run(make_request())
