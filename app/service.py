import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
import redis.asyncio as redis

from app.config import Settings
from app.domain import (
    RecipientError,
    RenderError,
    WebhookRejected,
    ensure_content,
    render,
    validate_recipient,
    validate_template_id,
    webhook_transition,
)
from app.errors import DomainError
from app.queue import enqueue_send
from app.schemas import NotificationIn, TemplateIn, WebhookIn

LOG_COLUMNS = """
    id, idempotency_key, channel, recipient, template_id, subject, body, payload,
    simulate_failure, status, attempt, generation, error_message, provider_message_id,
    next_attempt_at, created_at, updated_at, sent_at, delivered_at, opened_at
"""


def _payload(value: Any) -> dict:
    if isinstance(value, str):
        return json.loads(value)
    if value is None:
        return {}
    return dict(value)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def dump_log(row: asyncpg.Record) -> dict:
    return {
        "id": str(row["id"]),
        "idempotency_key": row["idempotency_key"],
        "channel": row["channel"],
        "recipient": row["recipient"],
        "template_id": row["template_id"],
        "subject": row["subject"],
        "body": row["body"],
        "data": _payload(row["payload"]),
        "simulate_failure": row["simulate_failure"],
        "status": row["status"],
        "attempt": row["attempt"],
        "generation": row["generation"],
        "error_message": row["error_message"],
        "provider_message_id": row["provider_message_id"],
        "next_attempt_at": _iso(row["next_attempt_at"]),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "sent_at": _iso(row["sent_at"]),
        "delivered_at": _iso(row["delivered_at"]),
        "opened_at": _iso(row["opened_at"]),
    }


def dump_template(row: asyncpg.Record) -> dict:
    return {
        "id": row["id"],
        "channel": row["channel"],
        "subject": row["subject"],
        "body": row["body"],
    }


def dump_channel(row: asyncpg.Record) -> dict:
    return {
        "channel": row["channel"],
        "title": row["title"],
        "mode": row["mode"],
        "rate_limit_per_minute": row["rate_limit_per_minute"],
        "cost_units": row["cost_units"],
        "failure_probability": row["failure_probability"],
        "enabled": row["enabled"],
    }


async def _reserve_slot(client: redis.Redis, channel: str, limit: int) -> bool:
    bucket = int(time.time()) // 60
    key = f"rate:{channel}:{bucket}"
    value = await client.incr(key)
    if value == 1:
        await client.expire(key, 90)
    return int(value) <= limit


async def _find_idempotent(conn: asyncpg.Connection, key: str) -> asyncpg.Record | None:
    return await conn.fetchrow(
        f"SELECT {LOG_COLUMNS} FROM notification_logs WHERE idempotency_key = $1",
        key,
    )


async def accept_notification(
    db: asyncpg.Pool,
    arq,
    cache: redis.Redis,
    settings: Settings,
    incoming: NotificationIn,
) -> tuple[dict, bool]:
    try:
        recipient = validate_recipient(incoming.channel, incoming.recipient)
        template_id = validate_template_id(incoming.template_id)
    except (RecipientError, RenderError) as exc:
        raise DomainError(str(exc), 422) from exc

    async with db.acquire() as conn:
        if incoming.idempotency_key:
            existing = await _find_idempotent(conn, incoming.idempotency_key)
            if existing is not None:
                if existing["status"] == "accepted" and existing["attempt"] == 0:
                    await enqueue_send(arq, str(existing["id"]), existing["generation"], 1, None)
                return dump_log(existing), False

        template = await conn.fetchrow(
            "SELECT id, channel, subject, body FROM notification_templates WHERE id = $1",
            template_id,
        )
        if template is None:
            raise DomainError("шаблон не найден", 404)
        if template["channel"] != incoming.channel:
            raise DomainError("шаблон принадлежит другому каналу", 422)
        policy = await conn.fetchrow(
            """
            SELECT channel, mode, rate_limit_per_minute, enabled
            FROM channel_policies
            WHERE channel = $1
            """,
            incoming.channel,
        )
        if policy is None or not policy["enabled"]:
            raise DomainError("канал выключен", 409)

        try:
            subject = render(template["subject"], incoming.data) if template["subject"] else None
            body = render(template["body"], incoming.data)
            ensure_content(incoming.channel, subject, body)
        except RenderError as exc:
            raise DomainError(str(exc), 422) from exc

        allowed = await _reserve_slot(cache, incoming.channel, policy["rate_limit_per_minute"])
        if not allowed:
            raise DomainError(
                f"лимит канала {incoming.channel}: {policy['rate_limit_per_minute']} в минуту",
                429,
            )

        notification_id = uuid.uuid4()
        try:
            row = await conn.fetchrow(
                f"""
                INSERT INTO notification_logs (
                    id, idempotency_key, channel, recipient, template_id, subject, body,
                    payload, simulate_failure, status
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'accepted')
                RETURNING {LOG_COLUMNS}
                """,
                notification_id,
                incoming.idempotency_key,
                incoming.channel,
                recipient,
                template_id,
                subject,
                body,
                incoming.data,
                incoming.simulate_failure,
            )
        except asyncpg.UniqueViolationError:
            if not incoming.idempotency_key:
                raise
            raced = await _find_idempotent(conn, incoming.idempotency_key)
            if raced is None:
                raise
            if raced["status"] == "accepted" and raced["attempt"] == 0:
                await enqueue_send(arq, str(raced["id"]), raced["generation"], 1, None)
            return dump_log(raced), False

    assert row is not None
    if row["status"] == "accepted" and row["attempt"] == 0:
        try:
            await enqueue_send(arq, str(row["id"]), row["generation"], 1, None)
        except Exception as exc:
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE notification_logs
                    SET status = 'dead',
                        error_message = 'не удалось поставить заявку в очередь',
                        updated_at = now()
                    WHERE id = $1
                    """,
                    row["id"],
                )
            raise DomainError("очередь недоступна", 503) from exc
    return dump_log(row), True


async def list_notifications(
    db: asyncpg.Pool,
    *,
    channel: str | None,
    status: str | None,
    limit: int,
    offset: int,
) -> list[dict]:
    clauses: list[str] = []
    args: list[Any] = []
    if channel:
        args.append(channel)
        clauses.append(f"channel = ${len(args)}")
    if status:
        args.append(status)
        clauses.append(f"status = ${len(args)}")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    args.extend([limit, offset])
    query = f"""
        SELECT {LOG_COLUMNS}
        FROM notification_logs
        {where}
        ORDER BY created_at DESC
        LIMIT ${len(args) - 1}
        OFFSET ${len(args)}
    """
    async with db.acquire() as conn:
        rows = await conn.fetch(query, *args)
    return [dump_log(row) for row in rows]


async def get_notification(db: asyncpg.Pool, notification_id: str) -> dict:
    try:
        parsed = uuid.UUID(notification_id)
    except ValueError as exc:
        raise DomainError("некорректный id", 404) from exc
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {LOG_COLUMNS} FROM notification_logs WHERE id = $1",
            parsed,
        )
    if row is None:
        raise DomainError("заявка не найдена", 404)
    return dump_log(row)


async def replay_notification(db: asyncpg.Pool, arq, notification_id: str) -> dict:
    try:
        parsed = uuid.UUID(notification_id)
    except ValueError as exc:
        raise DomainError("некорректный id", 404) from exc
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            UPDATE notification_logs
            SET status = 'accepted',
                attempt = 0,
                generation = generation + 1,
                error_message = NULL,
                provider_message_id = NULL,
                next_attempt_at = NULL,
                updated_at = now()
            WHERE id = $1 AND status = 'dead'
            RETURNING {LOG_COLUMNS}
            """,
            parsed,
        )
        if row is None:
            exists = await conn.fetchval(
                "SELECT 1 FROM notification_logs WHERE id = $1",
                parsed,
            )
            if not exists:
                raise DomainError("заявка не найдена", 404)
            raise DomainError("повторить можно только заявку из мёртвой очереди", 409)
    try:
        await enqueue_send(arq, str(row["id"]), row["generation"], 1, None)
    except Exception as exc:
        raise DomainError("очередь недоступна", 503) from exc
    return dump_log(row)


async def apply_webhook(db: asyncpg.Pool, incoming: WebhookIn) -> dict:
    try:
        parsed = uuid.UUID(incoming.notification_id)
    except ValueError as exc:
        raise DomainError("некорректный id", 404) from exc
    async with db.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                f"SELECT {LOG_COLUMNS} FROM notification_logs WHERE id = $1 FOR UPDATE",
                parsed,
            )
            if row is None:
                raise DomainError("заявка не найдена", 404)
            try:
                status = webhook_transition(row["status"], incoming.status)
            except WebhookRejected as exc:
                raise DomainError(str(exc), 409) from exc
            delivered_at = row["delivered_at"]
            opened_at = row["opened_at"]
            now = datetime.now(timezone.utc)
            if incoming.status in {"delivered", "opened"} and delivered_at is None:
                delivered_at = now
            if incoming.status == "opened":
                opened_at = opened_at or now
            error_message = row["error_message"]
            if incoming.status == "bounced":
                error_message = "провайдер сообщил об отказе"
            provider_message_id = incoming.provider_message_id or row["provider_message_id"]
            updated = await conn.fetchrow(
                f"""
                UPDATE notification_logs
                SET status = $2,
                    delivered_at = $3,
                    opened_at = $4,
                    error_message = $5,
                    provider_message_id = $6,
                    updated_at = now()
                WHERE id = $1
                RETURNING {LOG_COLUMNS}
                """,
                parsed,
                status,
                delivered_at,
                opened_at,
                error_message,
                provider_message_id,
            )
    return dump_log(updated)


async def notification_stats(db: asyncpg.Pool) -> dict:
    async with db.acquire() as conn:
        totals = await conn.fetchrow(
            """
            SELECT
                count(*) FILTER (WHERE channel = 'email' AND opened_at IS NOT NULL) AS email_opened,
                count(*) FILTER (WHERE channel = 'sms' AND delivered_at IS NOT NULL) AS sms_delivered,
                count(*) FILTER (WHERE status = 'dead') AS dead,
                count(*) AS total
            FROM notification_logs
            """
        )
        grouped = await conn.fetch(
            """
            SELECT channel, status, count(*) AS count
            FROM notification_logs
            GROUP BY channel, status
            ORDER BY channel, status
            """
        )
    return {
        "total": totals["total"],
        "email_opened": totals["email_opened"],
        "sms_delivered": totals["sms_delivered"],
        "dead": totals["dead"],
        "by_status": [
            {"channel": row["channel"], "status": row["status"], "count": row["count"]}
            for row in grouped
        ],
    }


async def list_templates(db: asyncpg.Pool) -> list[dict]:
    async with db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, channel, subject, body
            FROM notification_templates
            ORDER BY channel, id
            """
        )
    return [dump_template(row) for row in rows]


async def create_template(db: asyncpg.Pool, incoming: TemplateIn) -> dict:
    try:
        template_id = validate_template_id(incoming.id)
        ensure_content(incoming.channel, incoming.subject, incoming.body)
    except RenderError as exc:
        raise DomainError(str(exc), 422) from exc
    async with db.acquire() as conn:
        channel_exists = await conn.fetchval(
            "SELECT 1 FROM channel_policies WHERE channel = $1",
            incoming.channel,
        )
        if not channel_exists:
            raise DomainError("неизвестный канал", 422)
        try:
            row = await conn.fetchrow(
                """
                INSERT INTO notification_templates (id, channel, subject, body)
                VALUES ($1, $2, $3, $4)
                RETURNING id, channel, subject, body
                """,
                template_id,
                incoming.channel,
                incoming.subject,
                incoming.body,
            )
        except asyncpg.UniqueViolationError as exc:
            raise DomainError("такой шаблон уже есть", 409) from exc
    return dump_template(row)


async def list_channels(db: asyncpg.Pool) -> list[dict]:
    async with db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT channel, title, mode, rate_limit_per_minute, cost_units,
                   failure_probability, enabled
            FROM channel_policies
            ORDER BY channel
            """
        )
    return [dump_channel(row) for row in rows]


def retry_moment(delay_seconds: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
