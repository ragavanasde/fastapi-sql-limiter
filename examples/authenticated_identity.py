"""Per-account limiting after a minimal bearer authentication dependency."""

from __future__ import annotations

import hashlib
import hmac
import os
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from fastapi_sql_limiter import RateLimiter, rate_limit

database_url = os.environ["DATABASE_URL"]
expected_token_digest = os.environ["DEMO_API_KEY_SHA256"]
account_id = os.environ["DEMO_ACCOUNT_ID"]
bearer = HTTPBearer()
limiter = RateLimiter(database_url, create_schema=False, set_as_default=False)


async def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
) -> str:
    """Demo only: replace with the application's real authentication lookup."""

    supplied_digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
    if not hmac.compare_digest(supplied_digest, expected_token_digest):
        raise HTTPException(401, "Invalid credential")
    request.state.account_id = account_id
    return account_id


def authenticated_account(request: Request) -> str:
    return f"account:{request.state.account_id}"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await limiter.init_db()
    yield
    await limiter.close()


app = FastAPI(lifespan=lifespan)


@app.get("/account")
@rate_limit(
    limit=20,
    window=60,
    limiter=limiter,
    key_func=authenticated_account,
)
async def account(_: Annotated[str, Depends(authenticate)]) -> dict[str, str]:
    # The limiter database receives only a digest of "account:<internal id>".
    return {"account_id": account_id}
