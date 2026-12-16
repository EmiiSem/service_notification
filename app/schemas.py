from typing import Literal

from pydantic import BaseModel, Field, field_validator

Channel = Literal["email", "sms", "push", "telegram"]
WebhookStatus = Literal["delivered", "opened", "bounced"]


class NotificationIn(BaseModel):
    channel: Channel
    recipient: str = Field(min_length=1, max_length=512)
    template_id: str = Field(min_length=1, max_length=64)
    data: dict[str, str] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=128)
    simulate_failure: bool = False

    @field_validator("data")
    @classmethod
    def limited_data(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 30:
            raise ValueError("слишком много полей шаблона")
        for key, item in value.items():
            if len(key) > 32:
                raise ValueError("слишком длинное имя поля")
            if len(item) > 2000:
                raise ValueError(f"поле {key} длиннее 2000 символов")
        return value

    @field_validator("idempotency_key")
    @classmethod
    def blank_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class TemplateIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    channel: Channel
    subject: str | None = Field(default=None, max_length=200)
    body: str = Field(min_length=1, max_length=100_000)


class WebhookIn(BaseModel):
    notification_id: str
    status: WebhookStatus
    provider_message_id: str | None = Field(default=None, max_length=256)
