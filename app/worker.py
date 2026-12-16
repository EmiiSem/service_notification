import logging
import os

import asyncpg
from arq.connections import RedisSettings
from arq.cron import cron

from app.config import load_settings
from app.db import apply_schema, create_pool
from app.domain import failure_plan
from app.errors import ProviderError
from app.providers import build_provider
from app.queue import enqueue_send
from app.service import retry_moment

log = logging.getLogger(__name__)


async def heartbeat(ctx) -> None:
    await ctx["redis"].set("worker:heartbeat", "1", ex=30)


async def startup(ctx) -> None:
    settings = load_settings()
    ctx["settings"] = settings
    ctx["db"] = await create_pool(settings)
    await apply_schema(ctx["db"])
    await heartbeat(ctx)
    log.info(
        "worker ready smtp=%s telegram=%s",
        settings.smtp_ready,
        settings.telegram_ready,
    )


async def shutdown(ctx) -> None:
    pool = ctx.get("db")
    if pool is not None:
        await pool.close()


async def _mark_failure(
    conn: asyncpg.Connection,
    notification_id: str,
    *,
    status: str,
    error: str,
    next_at,
) -> None:
    await conn.execute(
        """
        UPDATE notification_logs
        SET status = $2,
            error_message = $3,
            next_attempt_at = $4,
            updated_at = now()
        WHERE id = $1::uuid
        """,
        notification_id,
        status,
        error[:500],
        next_at,
    )


async def send_notification(ctx, notification_id: str) -> str:
    settings = ctx["settings"]
    pool: asyncpg.Pool = ctx["db"]
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE notification_logs
            SET status = 'sending',
                attempt = attempt + 1,
                next_attempt_at = NULL,
                updated_at = now()
            WHERE id = $1::uuid
              AND (
                    status IN ('accepted', 'retry')
                    OR (
                        status = 'sending'
                        AND updated_at < now() - interval '2 minutes'
                    )
                  )
            RETURNING id, channel, recipient, subject, body, attempt, generation, simulate_failure
            """,
            notification_id,
        )
        if row is None:
            return "skipped"
        policy = await conn.fetchrow(
            """
            SELECT mode, failure_probability, enabled
            FROM channel_policies
            WHERE channel = $1
            """,
            row["channel"],
        )
    if policy is None or not policy["enabled"]:
        async with pool.acquire() as conn:
            await _mark_failure(
                conn,
                notification_id,
                status="dead",
                error="канал выключен",
                next_at=None,
            )
        return "dead"

    try:
        if row["simulate_failure"]:
            raise ProviderError("учебный сбой провайдера")
        provider = build_provider(
            row["channel"],
            settings,
            mode=policy["mode"],
            failure_probability=float(policy["failure_probability"]),
        )
        message_id = await provider.send(
            recipient=row["recipient"],
            subject=row["subject"],
            body=row["body"],
        )
    except ProviderError as exc:
        status, delay = failure_plan(
            row["attempt"],
            settings.retry_delays,
            permanent=exc.permanent,
        )
        error = str(exc)
    except Exception:
        log.exception("send failed id=%s channel=%s", notification_id, row["channel"])
        status, delay = failure_plan(row["attempt"], settings.retry_delays, permanent=False)
        error = "внутренняя ошибка отправки"
    else:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE notification_logs
                SET status = 'sent',
                    provider_message_id = $2,
                    error_message = NULL,
                    sent_at = now(),
                    next_attempt_at = NULL,
                    updated_at = now()
                WHERE id = $1::uuid
                """,
                notification_id,
                message_id,
            )
        log.info("sent id=%s channel=%s attempt=%s", notification_id, row["channel"], row["attempt"])
        return "sent"

    next_at = retry_moment(delay) if delay is not None else None
    async with pool.acquire() as conn:
        await _mark_failure(
            conn,
            notification_id,
            status=status,
            error=error,
            next_at=next_at,
        )
    if status == "retry" and delay is not None:
        try:
            await enqueue_send(
                ctx["redis"],
                notification_id,
                row["generation"],
                row["attempt"] + 1,
                delay,
            )
        except Exception:
            log.exception("retry enqueue failed id=%s", notification_id)
            async with pool.acquire() as conn:
                await _mark_failure(
                    conn,
                    notification_id,
                    status="dead",
                    error="не удалось поставить повтор в очередь",
                    next_at=None,
                )
            return "dead"
    else:
        log.info("dead id=%s channel=%s attempt=%s", notification_id, row["channel"], row["attempt"])
    return status


def _redis_settings() -> RedisSettings:
    url = os.environ.get("REDIS_URL", "").strip()
    if not url:
        raise RuntimeError("REDIS_URL is not set")
    return RedisSettings.from_dsn(url)


class WorkerSettings:
    functions = [send_notification]
    cron_jobs = [cron(heartbeat, second=set(range(0, 60, 10)), run_at_startup=True)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = _redis_settings()
    max_tries = 1
    job_timeout = 40
