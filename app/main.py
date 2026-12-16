import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as redis
from arq.connections import RedisSettings
from arq.connections import create_pool as create_arq_pool
from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from app.config import load_settings
from app.db import apply_schema, create_pool
from app.errors import DomainError
from app.schemas import NotificationIn, TemplateIn, WebhookIn
from app.service import (
    accept_notification,
    apply_webhook,
    create_template,
    get_notification,
    list_channels,
    list_notifications,
    list_templates,
    notification_stats,
    replay_notification,
)

log = logging.getLogger(__name__)
INDEX = Path(__file__).parent / "static" / "index.html"
STATUSES = {
    "accepted",
    "sending",
    "sent",
    "retry",
    "dead",
    "delivered",
    "opened",
    "bounced",
}
CHANNELS = {"email", "sms", "push", "telegram"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    settings = load_settings()
    app.state.settings = settings
    app.state.db = await create_pool(settings)
    await apply_schema(app.state.db)
    app.state.redis = redis.from_url(settings.redis_url)
    app.state.arq = await create_arq_pool(RedisSettings.from_dsn(settings.redis_url))
    log.info("api ready smtp=%s telegram=%s", settings.smtp_ready, settings.telegram_ready)
    try:
        yield
    finally:
        await app.state.arq.close()
        await app.state.redis.aclose()
        await app.state.db.close()


app = FastAPI(title="Notification Service", version="0.2.0", lifespan=lifespan)


@app.exception_handler(DomainError)
async def handle_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse({"detail": exc.message}, status_code=exc.status_code)


def _api_key(request: Request, x_api_key: str | None) -> None:
    expected = request.app.state.settings.api_key
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise DomainError("Неверный ключ API", 401)


def _webhook_secret(request: Request, secret: str | None) -> None:
    expected = request.app.state.settings.webhook_secret
    if not secret or not secrets.compare_digest(secret, expected):
        raise DomainError("Неверный секрет webhook", 401)


@app.get("/")
async def index():
    return FileResponse(INDEX, headers={"Cache-Control": "no-store"})


@app.get("/health")
async def health(request: Request):
    settings = request.app.state.settings
    postgres_ok, postgres_error = await _check_postgres(request.app.state.db)
    redis_ok, redis_error = await _check_redis(request.app.state.redis)
    worker_ok, worker_error = await _check_worker(request.app.state.redis) if redis_ok else (False, redis_error)
    ready = postgres_ok and redis_ok and worker_ok
    return JSONResponse(
        {
            "status": "ok" if ready else "degraded",
            "postgres": {"ok": postgres_ok, "error": postgres_error},
            "redis": {"ok": redis_ok, "error": redis_error},
            "worker": {"ok": worker_ok, "error": worker_error},
            "retry_seconds": list(settings.retry_delays),
            "channels": {
                "email": {"mode": "live", "configured": settings.smtp_ready},
                "telegram": {"mode": "live", "configured": settings.telegram_ready},
                "sms": {"mode": "stub", "configured": True},
                "push": {"mode": "live", "configured": bool(settings.ntfy_server)},
            },
        },
        status_code=200 if ready else 503,
    )


@app.post("/notifications", status_code=202)
async def post_notification(
    request: Request,
    incoming: NotificationIn,
    x_api_key: str | None = Header(default=None),
):
    _api_key(request, x_api_key)
    body, created = await accept_notification(
        request.app.state.db,
        request.app.state.arq,
        request.app.state.redis,
        request.app.state.settings,
        incoming,
    )
    body["idempotent"] = not created
    return JSONResponse(
        body,
        status_code=202,
        headers={"Location": f"/notifications/{body['id']}"},
    )


@app.get("/notifications")
async def get_notifications(
    request: Request,
    channel: str | None = None,
    status: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    x_api_key: str | None = Header(default=None),
):
    _api_key(request, x_api_key)
    if channel is not None and channel not in CHANNELS:
        raise DomainError("неизвестный канал", 422)
    if status is not None and status not in STATUSES:
        raise DomainError("неизвестный статус", 422)
    items = await list_notifications(
        request.app.state.db,
        channel=channel,
        status=status,
        limit=limit,
        offset=offset,
    )
    return {"items": items}


@app.get("/notifications/{notification_id}")
async def get_one(
    request: Request,
    notification_id: str,
    x_api_key: str | None = Header(default=None),
):
    _api_key(request, x_api_key)
    return await get_notification(request.app.state.db, notification_id)


@app.post("/notifications/{notification_id}/replay", status_code=202)
async def replay(
    request: Request,
    notification_id: str,
    x_api_key: str | None = Header(default=None),
):
    _api_key(request, x_api_key)
    return await replay_notification(request.app.state.db, request.app.state.arq, notification_id)


@app.get("/stats")
async def stats(request: Request, x_api_key: str | None = Header(default=None)):
    _api_key(request, x_api_key)
    return await notification_stats(request.app.state.db)


@app.get("/templates")
async def templates(request: Request, x_api_key: str | None = Header(default=None)):
    _api_key(request, x_api_key)
    return {"items": await list_templates(request.app.state.db)}


@app.post("/templates", status_code=201)
async def post_template(
    request: Request,
    incoming: TemplateIn,
    x_api_key: str | None = Header(default=None),
):
    _api_key(request, x_api_key)
    return await create_template(request.app.state.db, incoming)


@app.get("/channels")
async def channels(request: Request, x_api_key: str | None = Header(default=None)):
    _api_key(request, x_api_key)
    return {"items": await list_channels(request.app.state.db)}


@app.post("/webhooks/provider")
async def provider_webhook(
    request: Request,
    incoming: WebhookIn,
    x_webhook_secret: str | None = Header(default=None),
):
    _webhook_secret(request, x_webhook_secret)
    return await apply_webhook(request.app.state.db, incoming)


async def _check_postgres(pool) -> tuple[bool, str | None]:
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return True, None
    except Exception as exc:
        return False, str(exc)


async def _check_redis(client) -> tuple[bool, str | None]:
    try:
        await client.ping()
        return True, None
    except Exception as exc:
        return False, str(exc)


async def _check_worker(client) -> tuple[bool, str | None]:
    try:
        value = await client.get("worker:heartbeat")
    except Exception as exc:
        return False, str(exc)
    if not value:
        return False, "воркер не присылал heartbeat"
    return True, None
