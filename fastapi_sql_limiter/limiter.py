"""FastAPI-facing rate limiter and endpoint decorator."""

from __future__ import annotations

import hashlib
import inspect
import time
from dataclasses import dataclass
from functools import wraps
from typing import Any, Awaitable, Callable, Literal, Mapping, Optional, Protocol, Union

from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool

from .exceptions import (
    RateLimiterNotConfiguredError,
    RateLimiterUnavailable,
    RateLimitExceeded,
)
from .storage import PostgresStorage, StorageWindow

_MAX_IDENTITY_BYTES = 4_096
_POSTGRES_BIGINT_MAX = 9_223_372_036_854_775_807


class RateLimitStorage(Protocol):
    """Storage behavior required by :class:`RateLimiter`."""

    async def initialize(self) -> None: ...

    async def increment_window(self, key: str, window: int) -> StorageWindow: ...

    async def increment(
        self, key: str, window_start: int, expires_at: int
    ) -> int: ...

    async def cleanup(
        self,
        expired_before: Optional[int] = None,
        *,
        batch_size: int = 1_000,
    ) -> int: ...

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class RateLimitInfo:
    """Result of a single rate-limit check."""

    allowed: bool
    limit: int
    remaining: int
    reset_at: int
    retry_after: float


@dataclass(frozen=True, slots=True)
class RateLimitEvent:
    """Privacy-preserving operational event emitted after a limit check."""

    outcome: Literal["allowed", "rejected", "error"]
    limit: int
    window: int
    remaining: int | None
    elapsed_seconds: float
    error_type: str | None = None


KeyFunction = Callable[[Request], Union[str, Awaitable[str]]]
Endpoint = Callable[..., Any]
Observer = Callable[[RateLimitEvent], Union[None, Awaitable[None]]]

_default_limiter: Optional["RateLimiter"] = None


def set_default_limiter(limiter: Optional["RateLimiter"]) -> None:
    """Set the process-wide limiter used by decorators without an explicit one."""

    global _default_limiter
    _default_limiter = limiter


def get_default_limiter() -> "RateLimiter":
    """Return the configured process-wide limiter."""

    if _default_limiter is None:
        raise RateLimiterNotConfiguredError(
            "no default limiter is configured; create RateLimiter or pass "
            "limiter= to @rate_limit"
        )
    return _default_limiter


class RateLimiter:
    """Coordinate rate-limit checks against a shared storage backend."""

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        storage: Optional[RateLimitStorage] = None,
        table_name: str = "fastapi_sql_limiter",
        min_pool_size: int = 1,
        max_pool_size: int = 10,
        connect_timeout: float = 10.0,
        acquire_timeout: float = 5.0,
        command_timeout: float = 5.0,
        create_schema: bool = True,
        set_as_default: bool = True,
        clock: Callable[[], float] = time.time,
        observer: Observer | None = None,
    ) -> None:
        if storage is not None and dsn is not None:
            raise ValueError("provide either dsn or storage, not both")
        self.storage: RateLimitStorage = (
            storage
            if storage is not None
            else PostgresStorage(
                dsn,
                table_name=table_name,
                min_pool_size=min_pool_size,
                max_pool_size=max_pool_size,
                connect_timeout=connect_timeout,
                acquire_timeout=acquire_timeout,
                command_timeout=command_timeout,
                create_schema=create_schema,
            )
        )
        self._clock = clock
        self._observer = observer
        if set_as_default:
            set_default_limiter(self)

    async def init_db(self) -> None:
        """Initialize storage and, when configured, create its schema."""

        await self.storage.initialize()

    async def check(self, key: str, *, limit: int, window: int) -> RateLimitInfo:
        """Increment a key's bucket and return the resulting limit state."""

        _validate_rule(limit, window)
        if not isinstance(key, str) or not key.strip():
            raise ValueError("key must be a non-empty string")
        if len(key) > 512:
            raise ValueError("key must not exceed 512 characters")

        # Different fixed-window durations can have the same aligned start
        # epoch. Scope every storage key by policy so their counters cannot
        # collide, including for direct callers and legacy storage adapters.
        storage_key = f"{window}:{key}"

        started = time.perf_counter()
        try:
            increment_window = getattr(self.storage, "increment_window", None)
            if callable(increment_window):
                state = await increment_window(storage_key, window)
                count = state.count
                reset_at = state.reset_at
                retry_after = state.retry_after
            else:
                # Compatibility path for storage adapters written for 0.2.x.
                now = self._clock()
                window_start = int(now // window) * window
                reset_at = window_start + window
                count = await self.storage.increment(
                    storage_key,
                    window_start,
                    reset_at,
                )
                retry_after = max(reset_at - now, 0.0)
        except Exception as exc:
            await self._observe(
                RateLimitEvent(
                    outcome="error",
                    limit=limit,
                    window=window,
                    remaining=None,
                    elapsed_seconds=time.perf_counter() - started,
                    error_type=type(exc).__name__,
                )
            )
            raise

        remaining = max(limit - count, 0)
        result = RateLimitInfo(
            allowed=count <= limit,
            limit=limit,
            remaining=remaining,
            reset_at=reset_at,
            retry_after=max(retry_after, 0.0),
        )
        await self._observe(
            RateLimitEvent(
                outcome="allowed" if result.allowed else "rejected",
                limit=limit,
                window=window,
                remaining=remaining,
                elapsed_seconds=time.perf_counter() - started,
            )
        )
        return result

    async def cleanup(
        self,
        expired_before: Optional[int] = None,
        *,
        batch_size: int = 1_000,
    ) -> int:
        """Remove one bounded batch of expired rate-limit buckets."""

        try:
            parameters: Mapping[str, inspect.Parameter] = inspect.signature(
                self.storage.cleanup
            ).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "batch_size" in parameters:
            return await self.storage.cleanup(
                expired_before,
                batch_size=batch_size,
            )
        return await self.storage.cleanup(expired_before)

    async def close(self) -> None:
        """Release resources owned by the storage backend."""

        await self.storage.close()

    async def __aenter__(self) -> "RateLimiter":
        await self.init_db()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _observe(self, event: RateLimitEvent) -> None:
        if self._observer is None:
            return
        try:
            result = self._observer(event)
            if inspect.isawaitable(result):
                await result
        except Exception:
            # Observability must never alter quota enforcement.
            return


def rate_limit(
    *,
    limit: int,
    window: int,
    limiter: Optional[RateLimiter] = None,
    key_func: Optional[KeyFunction] = None,
    namespace: Optional[str] = None,
) -> Callable[[Endpoint], Endpoint]:
    """Limit calls to a FastAPI endpoint.

    ``limit`` requests are allowed per fixed ``window`` in seconds. The
    default identity is the direct peer IP. Applications behind a trusted
    proxy should provide a key function that validates their forwarding
    headers or, preferably, returns an authenticated user or API-key ID.
    """

    _validate_rule(limit, window)
    if namespace is not None and not namespace.strip():
        raise ValueError("namespace must be a non-empty string")
    if namespace is not None and len(namespace) > 400:
        raise ValueError("namespace must not exceed 400 characters")

    def decorator(endpoint: Endpoint) -> Endpoint:
        endpoint_signature = inspect.signature(endpoint)
        request_parameter = _find_request_parameter(endpoint_signature)
        response_parameter = _find_response_parameter(endpoint_signature)
        injected_parameter: Optional[str] = None
        injected_response_parameter: Optional[str] = None
        exposed_signature = endpoint_signature

        if request_parameter is None:
            injected_parameter = _unique_parameter_name(
                endpoint_signature,
                "__rate_limit_request",
            )
            exposed_signature = _inject_parameter(
                exposed_signature,
                injected_parameter,
                Request,
            )

        if response_parameter is None:
            injected_response_parameter = _unique_parameter_name(
                exposed_signature,
                "__rate_limit_response",
            )
            exposed_signature = _inject_parameter(
                exposed_signature,
                injected_response_parameter,
                Response,
            )

        @wraps(endpoint)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            if injected_parameter is not None:
                request = kwargs.pop(injected_parameter)
            if injected_response_parameter is not None:
                response = kwargs.pop(injected_response_parameter)

            if request_parameter is not None or response_parameter is not None:
                bound = endpoint_signature.bind_partial(*args, **kwargs)
            if request_parameter is not None:
                request = bound.arguments[request_parameter]
            if response_parameter is not None:
                response = bound.arguments[response_parameter]

            active_limiter = limiter if limiter is not None else get_default_limiter()
            identity = await _resolve_identity(request, key_func)
            identity_bytes = identity.encode("utf-8")
            if len(identity_bytes) > _MAX_IDENTITY_BYTES:
                raise ValueError("rate-limit identity must not exceed 4096 UTF-8 bytes")
            digest = hashlib.sha256(identity_bytes).hexdigest()
            bucket_namespace = namespace or _default_namespace(request, endpoint)
            if len(bucket_namespace) > 400:
                namespace_hash = hashlib.sha256(
                    bucket_namespace.encode("utf-8")
                ).hexdigest()
                bucket_namespace = f"endpoint:{namespace_hash}"
            try:
                result = await active_limiter.check(
                    f"{bucket_namespace}:{digest}",
                    limit=limit,
                    window=window,
                )
            except Exception as exc:
                raise RateLimiterUnavailable() from exc
            request.state.rate_limit = result
            _apply_rate_limit_headers(response, result)
            if not result.allowed:
                raise RateLimitExceeded(
                    limit=result.limit,
                    reset_at=result.reset_at,
                    retry_after=result.retry_after,
                )

            if inspect.iscoroutinefunction(endpoint):
                endpoint_result = await endpoint(*args, **kwargs)
            else:
                endpoint_result = await run_in_threadpool(endpoint, *args, **kwargs)
            if isinstance(endpoint_result, Response):
                _apply_rate_limit_headers(endpoint_result, result)
            return endpoint_result

        wrapper.__signature__ = exposed_signature  # type: ignore[attr-defined]
        return wrapper

    return decorator


def _validate_rule(limit: int, window: int) -> None:
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= _POSTGRES_BIGINT_MAX
    ):
        raise ValueError("limit must be a positive PostgreSQL BIGINT")
    if (
        isinstance(window, bool)
        or not isinstance(window, int)
        or not 1 <= window <= _POSTGRES_BIGINT_MAX
    ):
        raise ValueError(
            "window must be a positive PostgreSQL BIGINT number of seconds"
        )


def _find_request_parameter(signature: inspect.Signature) -> Optional[str]:
    for name, parameter in signature.parameters.items():
        annotation = parameter.annotation
        if annotation is Request or (
            isinstance(annotation, str) and annotation.rsplit(".", 1)[-1] == "Request"
        ):
            return name
    return None


def _find_response_parameter(signature: inspect.Signature) -> Optional[str]:
    for name, parameter in signature.parameters.items():
        annotation = parameter.annotation
        if annotation is Response or (
            isinstance(annotation, str) and annotation.rsplit(".", 1)[-1] == "Response"
        ):
            return name
    return None


def _inject_parameter(
    signature: inspect.Signature,
    name: str,
    annotation: type[Any],
) -> inspect.Signature:
    parameters = list(signature.parameters.values())
    insertion_index = next(
        (
            index
            for index, parameter in enumerate(parameters)
            if parameter.kind is inspect.Parameter.VAR_KEYWORD
        ),
        len(parameters),
    )
    parameters.insert(
        insertion_index,
        inspect.Parameter(
            name,
            kind=inspect.Parameter.KEYWORD_ONLY,
            annotation=annotation,
        ),
    )
    return signature.replace(parameters=parameters)


def _unique_parameter_name(signature: inspect.Signature, base_name: str) -> str:
    name = base_name
    while name in signature.parameters:
        name = f"_{name}"
    return name


def _default_namespace(request: Request, endpoint: Endpoint) -> str:
    route = request.scope.get("route")
    route_path = getattr(route, "path", request.url.path)
    return (
        f"{endpoint.__module__}.{endpoint.__qualname__}:"
        f"{request.method}:{route_path}"
    )


def _apply_rate_limit_headers(response: Response, result: RateLimitInfo) -> None:
    response.headers["X-RateLimit-Limit"] = str(result.limit)
    response.headers["X-RateLimit-Remaining"] = str(result.remaining)
    response.headers["X-RateLimit-Reset"] = str(result.reset_at)


async def _resolve_identity(
    request: Request,
    key_func: Optional[KeyFunction],
) -> str:
    value: object
    if key_func is None:
        value = request.client.host if request.client is not None else "unknown-client"
    else:
        value = key_func(request)
        if inspect.isawaitable(value):
            value = await value
    if not isinstance(value, str) or not value.strip():
        raise ValueError("key_func must return a non-empty string")
    return value
