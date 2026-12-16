import json
from pathlib import Path

import asyncpg

from app.config import Settings

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def postgres_connect_kwargs(settings: Settings) -> dict:
    if settings.postgres_user and settings.postgres_password and settings.postgres_db:
        return {
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "user": settings.postgres_user,
            "password": settings.postgres_password,
            "database": settings.postgres_db,
        }
    if settings.database_url:
        return {"dsn": settings.database_url}
    raise RuntimeError("POSTGRES_* or DATABASE_URL is not set")


async def _prepare_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
        format="text",
    )


async def create_pool(settings: Settings) -> asyncpg.Pool:
    kwargs = postgres_connect_kwargs(settings)
    common = {"min_size": 1, "max_size": 5, "init": _prepare_connection}
    if "dsn" in kwargs:
        return await asyncpg.create_pool(dsn=kwargs["dsn"], **common)
    return await asyncpg.create_pool(**kwargs, **common)


def _statements(sql: str) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        current.append(line)
        if line.rstrip().endswith(";"):
            statement = "\n".join(current).strip().rstrip(";").strip()
            if statement:
                chunks.append(statement)
            current = []
    tail = "\n".join(current).strip()
    if tail:
        chunks.append(tail)
    return chunks


async def apply_schema(pool: asyncpg.Pool) -> None:
    statements = _statements(SCHEMA_PATH.read_text(encoding="utf-8"))
    async with pool.acquire() as conn:
        async with conn.transaction():
            for statement in statements:
                await conn.execute(statement)
