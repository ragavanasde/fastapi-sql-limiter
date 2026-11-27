import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, FastAPI, Request, Response
from httpx import ASGITransport, AsyncClient
from starlette.responses import JSONResponse

from fastapi_sql_limiter import RateLimiter, rate_limit
from fastapi_sql_limiter.storage import StorageWindow


class WindowStorage:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def initialize(self) -> None:
        return None

    async def increment_window(self, key: str, window: int) -> StorageWindow:
        self.counts[key] = self.counts.get(key, 0) + 1
        return StorageWindow(self.counts[key], 100, 100 + window, float(window))

    async def cleanup(
        self, expired_before: int | None = None, *, batch_size: int = 1_000
    ) -> int:
        return 0

    async def close(self) -> None:
        return None


def make_limiter() -> tuple[RateLimiter, WindowStorage]:
    storage = WindowStorage()
    limiter = RateLimiter(storage=storage, set_as_default=False)
    asyncio.run(limiter.init_db())
    return limiter, storage


def test_router_dependencies_middleware_parameters_body_and_openapi() -> None:
    limiter, _ = make_limiter()
    app = FastAPI()
    router = APIRouter(prefix="/v1")

    @app.middleware("http")
    async def add_identity(request: Request, call_next: Any) -> Response:
        request.state.account_id = request.headers.get("X-Account", "anonymous")
        return await call_next(request)

    async def authenticated(request: Request) -> str:
        return request.state.account_id

    def identity(request: Request) -> str:
        return request.state.account_id

    @router.post("/items/{item_id}", summary="Limited item update")
    @rate_limit(limit=2, window=30, limiter=limiter, key_func=identity)
    async def update_item(
        item_id: int,
        scale: int,
        payload: Annotated[dict[str, str], Body()],
        account: str = Depends(authenticated),
    ) -> dict[str, object]:
        return {
            "item_id": item_id,
            "scale": scale,
            "account": account,
            "payload": payload,
        }

    app.include_router(router)

    async def exercise() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/items/7?scale=3",
                headers={"X-Account": "tenant-1"},
                json={"name": "example"},
            )
        assert response.status_code == 200
        assert response.json() == {
            "item_id": 7,
            "scale": 3,
            "account": "tenant-1",
            "payload": {"name": "example"},
        }
        assert response.headers["x-ratelimit-remaining"] == "1"

    asyncio.run(exercise())

    operation = app.openapi()["paths"]["/v1/items/{item_id}"]["post"]
    parameter_names = {parameter["name"] for parameter in operation["parameters"]}
    assert parameter_names == {"item_id", "scale"}
    assert operation["summary"] == "Limited item update"
    assert "requestBody" in operation


def test_custom_response_receives_success_headers() -> None:
    limiter, _ = make_limiter()
    app = FastAPI()

    @app.get("/")
    @rate_limit(limit=3, window=20, limiter=limiter)
    async def root() -> JSONResponse:
        return JSONResponse({"ok": True}, headers={"X-Custom": "preserved"})

    async def exercise() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/")
        assert response.status_code == 200
        assert response.headers["x-custom"] == "preserved"
        assert response.headers["x-ratelimit-limit"] == "3"
        assert response.headers["x-ratelimit-remaining"] == "2"
        assert response.headers["x-ratelimit-reset"] == "120"

    asyncio.run(exercise())


def test_automatic_namespaces_isolate_route_templates() -> None:
    limiter, storage = make_limiter()
    app = FastAPI()

    @rate_limit(limit=1, window=10, limiter=limiter)
    async def shared_endpoint() -> dict[str, bool]:
        return {"ok": True}

    app.add_api_route("/first/{value}", shared_endpoint, methods=["GET"])
    app.add_api_route("/second/{value}", shared_endpoint, methods=["GET"])

    async def exercise() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/first/a")).status_code == 200
            assert (await client.get("/second/b")).status_code == 200
            assert (await client.get("/first/c")).status_code == 429

    asyncio.run(exercise())
    keys = list(storage.counts)
    assert len(keys) == 2
    assert any("/first/{value}" in key for key in keys)
    assert any("/second/{value}" in key for key in keys)


def test_explicit_namespace_can_share_a_policy_between_routes() -> None:
    limiter, _ = make_limiter()
    app = FastAPI()

    @app.get("/first")
    @rate_limit(limit=1, window=10, limiter=limiter, namespace="shared")
    async def first() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/second")
    @rate_limit(limit=1, window=10, limiter=limiter, namespace="shared")
    async def second() -> dict[str, bool]:
        return {"ok": True}

    async def exercise() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/first")).status_code == 200
            assert (await client.get("/second")).status_code == 429

    asyncio.run(exercise())


def test_shared_namespace_does_not_mix_different_window_durations() -> None:
    limiter, _ = make_limiter()
    app = FastAPI()

    @app.get("/minute")
    @rate_limit(limit=1, window=60, limiter=limiter, namespace="shared")
    async def minute() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/hour")
    @rate_limit(limit=1, window=3_600, limiter=limiter, namespace="shared")
    async def hour() -> dict[str, bool]:
        return {"ok": True}

    async def exercise() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/minute")).status_code == 200
            assert (await client.get("/hour")).status_code == 200
            assert (await client.get("/minute")).status_code == 429
            assert (await client.get("/hour")).status_code == 429

    asyncio.run(exercise())
