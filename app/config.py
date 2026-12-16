import os
from dataclasses import dataclass


def _text(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _retry_delays() -> tuple[int, ...]:
    raw = _text("NOTIFICATION_RETRY_SECONDS", "60,300,900")
    try:
        delays = tuple(int(part.strip()) for part in raw.split(",") if part.strip())
    except ValueError as exc:
        raise RuntimeError("NOTIFICATION_RETRY_SECONDS должен быть списком секунд") from exc
    if not delays or any(item < 0 for item in delays):
        raise RuntimeError("NOTIFICATION_RETRY_SECONDS должен содержать неотрицательные паузы")
    return delays


@dataclass(frozen=True)
class Settings:
    postgres_host: str
    postgres_port: int
    postgres_user: str
    postgres_password: str
    postgres_db: str
    database_url: str
    redis_url: str
    api_key: str
    webhook_secret: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    telegram_bot_token: str
    ntfy_server: str
    retry_delays: tuple[int, ...]

    @property
    def smtp_ready(self) -> bool:
        return bool(self.smtp_user and self.smtp_password and self.smtp_from)

    @property
    def telegram_ready(self) -> bool:
        return bool(self.telegram_bot_token)


def load_settings() -> Settings:
    api_key = _text("NOTIFICATION_API_KEY")
    webhook_secret = _text("WEBHOOK_SECRET")
    redis_url = _text("REDIS_URL")
    if not api_key:
        raise RuntimeError("NOTIFICATION_API_KEY is not set")
    if not webhook_secret:
        raise RuntimeError("WEBHOOK_SECRET is not set")
    if not redis_url:
        raise RuntimeError("REDIS_URL is not set")
    smtp_user = _text("SMTP_USER")
    try:
        smtp_port = int(_text("SMTP_PORT", "465") or "465")
        postgres_port = int(_text("POSTGRES_PORT", "5432") or "5432")
    except ValueError as exc:
        raise RuntimeError("SMTP_PORT и POSTGRES_PORT должны быть числами") from exc
    return Settings(
        postgres_host=_text("POSTGRES_HOST", "localhost") or "localhost",
        postgres_port=postgres_port,
        postgres_user=_text("POSTGRES_USER"),
        postgres_password=os.environ.get("POSTGRES_PASSWORD", ""),
        postgres_db=_text("POSTGRES_DB"),
        database_url=_text("DATABASE_URL"),
        redis_url=redis_url,
        api_key=api_key,
        webhook_secret=webhook_secret,
        smtp_host=_text("SMTP_HOST", "smtp.mail.ru") or "smtp.mail.ru",
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_password=os.environ.get("SMTP_PASSWORD", "").strip(),
        smtp_from=_text("SMTP_FROM") or smtp_user,
        telegram_bot_token=_text("TELEGRAM_BOT_TOKEN"),
        ntfy_server=_text("NTFY_SERVER", "https://ntfy.sh") or "https://ntfy.sh",
        retry_delays=_retry_delays(),
    )
