import logging
import random
import uuid
from email.message import EmailMessage
from email.utils import make_msgid

import aiosmtplib
import httpx

from app.config import Settings
from app.errors import ProviderError

log = logging.getLogger(__name__)


class EmailProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, *, recipient: str, subject: str | None, body: str) -> str:
        settings = self.settings
        if not settings.smtp_ready:
            raise ProviderError(
                "SMTP Mail.ru не настроен: укажите SMTP_USER и SMTP_PASSWORD в .env",
                permanent=True,
            )
        message = EmailMessage()
        message["From"] = settings.smtp_from
        message["To"] = recipient
        message["Subject"] = subject or ""
        message_id = make_msgid(domain="mail.ru")
        message["Message-ID"] = message_id
        message.set_content(body)
        kwargs = {
            "hostname": settings.smtp_host,
            "port": settings.smtp_port,
            "username": settings.smtp_user,
            "password": settings.smtp_password,
            "timeout": 20,
        }
        if settings.smtp_port == 465:
            kwargs["use_tls"] = True
        else:
            kwargs["start_tls"] = True
        try:
            await aiosmtplib.send(message, **kwargs)
        except aiosmtplib.SMTPAuthenticationError as exc:
            raise ProviderError(
                "Mail.ru отклонил логин или пароль внешнего приложения",
                permanent=True,
            ) from exc
        except aiosmtplib.SMTPRecipientsRefused as exc:
            raise ProviderError("Mail.ru не принял адрес получателя", permanent=True) from exc
        except aiosmtplib.SMTPException as exc:
            raise ProviderError(f"SMTP временно недоступен: {exc}") from exc
        return message_id


class TelegramProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, *, recipient: str, subject: str | None, body: str) -> str:
        token = self.settings.telegram_bot_token
        if not token:
            raise ProviderError(
                "Telegram не настроен: укажите TELEGRAM_BOT_TOKEN в .env",
                permanent=True,
            )
        text = f"{subject}\n\n{body}" if subject else body
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(url, json={"chat_id": recipient, "text": text})
        except httpx.HTTPError as exc:
            log.warning("telegram transport error: %s", type(exc).__name__)
            raise ProviderError("нет соединения с Telegram") from None
        try:
            payload = response.json()
        except ValueError:
            raise ProviderError("Telegram вернул не JSON") from None
        if payload.get("ok"):
            return str(payload["result"]["message_id"])
        description = str(payload.get("description") or "ошибка Telegram")[:300]
        permanent = response.status_code in {400, 401, 403, 404}
        raise ProviderError(description, permanent=permanent)


class NtfyProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, *, recipient: str, subject: str | None, body: str) -> str:
        url = self.settings.ntfy_server.rstrip("/")
        payload = {
            "topic": recipient,
            "title": (subject or "Уведомление").replace("\n", " ")[:200],
            "message": body,
        }
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            log.warning("ntfy transport error: %s", type(exc).__name__)
            raise ProviderError("нет соединения с ntfy") from None
        if response.status_code >= 400:
            detail = response.text.strip().replace("\n", " ")[:200] or "ошибка ntfy"
            permanent = response.status_code in {400, 401, 403, 404}
            raise ProviderError(detail, permanent=permanent)
        try:
            payload = response.json()
        except ValueError:
            return "ntfy"
        message_id = payload.get("id")
        return str(message_id) if message_id else "ntfy"


class StubProvider:
    def __init__(self, channel: str, failure_probability: float) -> None:
        self.channel = channel
        self.failure_probability = failure_probability

    async def send(self, *, recipient: str, subject: str | None, body: str) -> str:
        del recipient, subject, body
        if self.failure_probability > 0 and random.random() < self.failure_probability:
                raise ProviderError(f"{self.channel}: учебный отказ по вероятности канала")
        return f"{self.channel}-stub-{uuid.uuid4()}"


def build_provider(channel: str, settings: Settings, *, mode: str, failure_probability: float):
    if channel == "email" and mode == "live":
        return EmailProvider(settings)
    if channel == "telegram" and mode == "live":
        return TelegramProvider(settings)
    if channel == "push" and mode == "live":
        return NtfyProvider(settings)
    return StubProvider(channel, failure_probability)
