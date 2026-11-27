import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from fastapi_sql_limiter import RateLimiter, rate_limit

database_url = os.environ.get("DATABASE_URL")
if database_url is None:
    raise RuntimeError("Set DATABASE_URL before starting the example application")

limiter = RateLimiter(dsn=database_url, set_as_default=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await limiter.init_db()
    yield
    await limiter.close()


app = FastAPI(lifespan=lifespan)


@app.get("/")
@rate_limit(limit=3, window=10, limiter=limiter)
async def root() -> dict[str, str]:
    return {"msg": "Hello"}


if __name__ == "__main__":
    try:
        import uvicorn
    except ImportError as exc:
        raise RuntimeError("Install uvicorn to run this example") from exc
    uvicorn.run(app, host="127.0.0.1", port=8000)
