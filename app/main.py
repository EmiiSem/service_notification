import os
from pathlib import Path

import asyncpg
import redis.asyncio as redis
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="Notification Service", version="0.1.0")

INDEX = Path(__file__).parent / "static" / "index.html"


@app.get("/")
async def index():
    return FileResponse(INDEX)


@app.get("/health")
async def health():
    postgres_ok, postgres_error = await _check_postgres()
    redis_ok, redis_error = await _check_redis()
    ready = postgres_ok and redis_ok
    return JSONResponse(
        {
            "status": "ok" if ready else "degraded",
            "postgres": {"ok": postgres_ok, "error": postgres_error},
            "redis": {"ok": redis_ok, "error": redis_error},
        },
        status_code=200 if ready else 503,
    )


async def _check_postgres() -> tuple[bool, str | None]:
    conn = None
    try:
        conn = await asyncpg.connect(**_postgres_kwargs(), timeout=3)
        await conn.fetchval("SELECT 1")
        return True, None
    except Exception as exc:
        return False, str(exc)
    finally:
        if conn is not None:
            await conn.close()


def _postgres_kwargs() -> dict:
    user = os.environ.get("POSTGRES_USER")
    password = os.environ.get("POSTGRES_PASSWORD")
    database = os.environ.get("POSTGRES_DB")
    if user and password and database:
        return {
            "host": os.environ.get("POSTGRES_HOST", "localhost"),
            "port": int(os.environ.get("POSTGRES_PORT", "5432")),
            "user": user,
            "password": password,
            "database": database,
        }
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("POSTGRES_* or DATABASE_URL is not set")
    return {"dsn": url}


async def _check_redis() -> tuple[bool, str | None]:
    url = os.environ.get("REDIS_URL")
    if not url:
        return False, "REDIS_URL is not set"
    client = redis.from_url(url, socket_connect_timeout=3, socket_timeout=3)
    try:
        await client.ping()
        return True, None
    except Exception as exc:
        return False, str(exc)
    finally:
        await client.aclose()
