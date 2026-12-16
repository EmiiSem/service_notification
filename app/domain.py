import re
from string import Formatter

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[1-9]\d{9,14}$")
TELEGRAM_RE = re.compile(r"^(@[A-Za-z][A-Za-z0-9_]{4,31}|-?\d{5,20})$")
PUSH_RE = re.compile(r"^[-_A-Za-z0-9]{1,64}$")
TEMPLATE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")

BODY_LIMITS = {
    "email": 100_000,
    "sms": 1_000,
    "push": 2_000,
    "telegram": 4_000,
}


class RenderError(ValueError):
    pass


class RecipientError(ValueError):
    pass


class WebhookRejected(ValueError):
    pass


def next_delay(failed_attempts: int, delays: tuple[int, ...]) -> int | None:
    """Пауза перед следующим повтором.

    failed_attempts — сколько отправок уже закончились ошибкой.
    delays — паузы в секундах, по умолчанию 60, 300 и 900.
    None значит, что повторы кончились и заявка идёт в мёртвую очередь.
    """
    index = failed_attempts - 1
    if index < 0 or index >= len(delays):
        return None
    return delays[index]


def failure_plan(
    failed_attempts: int,
    delays: tuple[int, ...],
    *,
    permanent: bool,
) -> tuple[str, int | None]:
    if permanent:
        return "dead", None
    delay = next_delay(failed_attempts, delays)
    if delay is None:
        return "dead", None
    return "retry", delay


def validate_recipient(channel: str, recipient: str) -> str:
    value = recipient.strip()
    if channel == "email":
        if not EMAIL_RE.fullmatch(value):
            raise RecipientError("для email нужен адрес вида name@domain")
        return value
    if channel == "sms":
        compact = re.sub(r"[\s()-]", "", value)
        if not PHONE_RE.fullmatch(compact):
            raise RecipientError("для SMS нужен номер из 10–15 цифр, можно с +")
        return compact
    if channel == "telegram":
        if not TELEGRAM_RE.fullmatch(value):
            raise RecipientError("для Telegram нужен chat_id или @channel")
        return value
    if channel == "push":
        if not PUSH_RE.fullmatch(value):
            raise RecipientError("для push нужна тема ntfy: латиница, цифры, - и _")
        return value
    raise RecipientError("неизвестный канал")


def validate_template_id(template_id: str) -> str:
    if not TEMPLATE_ID_RE.fullmatch(template_id):
        raise RenderError("id шаблона: латиница, цифры и _, с буквы")
    return template_id


def render(template: str, data: dict[str, str]) -> str:
    formatter = Formatter()
    for _, name, _, _ in formatter.parse(template):
        if name is None:
            continue
        if not FIELD_RE.fullmatch(name):
            raise RenderError(f"поле шаблона {name!r} недопустимо")
        if name not in data:
            raise RenderError(f"не хватает поля {name}")
    try:
        return formatter.vformat(template, [], data)
    except (IndexError, ValueError) as exc:
        raise RenderError("шаблон нельзя заполнить этими данными") from exc


def ensure_content(channel: str, subject: str | None, body: str) -> None:
    if channel == "email" and not (subject and subject.strip()):
        raise RenderError("у письма нет темы")
    if subject is not None and len(subject) > 200:
        raise RenderError("тема длиннее 200 символов")
    if not body.strip():
        raise RenderError("текст пустой")
    limit = BODY_LIMITS[channel]
    if len(body) > limit:
        raise RenderError(f"текст длиннее {limit} символов")


def webhook_transition(current: str, event: str) -> str:
    if current in {"dead", "accepted", "retry", "sending", "bounced"}:
        raise WebhookRejected("для этого статуса событие провайдера не принимается")
    if event == "bounced":
        if current != "sent":
            raise WebhookRejected("отказ можно записать только после отправки")
        return "bounced"
    if event == "delivered":
        if current == "opened":
            return "opened"
        if current in {"sent", "delivered"}:
            return "delivered"
        raise WebhookRejected("доставку можно отметить только у отправленного")
    if event == "opened":
        if current in {"sent", "delivered", "opened"}:
            return "opened"
        raise WebhookRejected("открытие можно отметить только у отправленного")
    raise WebhookRejected("неизвестное событие")
