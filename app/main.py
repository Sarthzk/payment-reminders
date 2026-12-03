import logging
import time
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from sqlalchemy import text

from app import config, errors
from app.api import router
from app.db import engine, init_schema

log = logging.getLogger("app")
_redis = aioredis.from_url(config.REDIS_URL, socket_connect_timeout=0.2, socket_timeout=0.2)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_schema()
    yield


app = FastAPI(title="Payment Reminders", lifespan=lifespan)
errors.install(app)
app.include_router(router)


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    """Fixed-window limit per client IP. Fails OPEN: Redis being down must not take the API down.
    Keyed on IP, not X-User-Id: that header is chosen by the caller, so keying on it let anyone dodge the limit.
    shortcut: behind a load balancer run uvicorn with --proxy-headers and --forwarded-allow-ips so this is the real client IP."""
    who = request.client.host if request.client else "anon"
    key = f"rl:{who}:{int(time.time() // 60)}"
    try:
        n = await _redis.incr(key)
        if n == 1:
            await _redis.expire(key, 70)
        if n > config.RATE_LIMIT_PER_MIN:
            return errors._resp(429, "Too many requests", "Rate limit exceeded; retry shortly.", request, {"Retry-After": "30"})
    except Exception:
        log.warning("rate limiter unavailable, failing open")
    return await call_next(request)


@app.get("/healthz")
async def healthz():
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return {"status": "ok"}
