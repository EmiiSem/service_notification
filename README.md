# Notification Service

Сервис принимает заявку на уведомление и сразу отвечает «принято». Письмо, сообщение в Telegram и push уходят в фоне. SMS пока отвечает локальной заглушкой и остаётся только в журнале.

Страница сервиса: [http://localhost:8000](http://localhost:8000).

## Запуск

```bash
docker compose up -d --build
```

Поднимаются четыре части: API на порту 8000, воркер Arq, PostgreSQL и Redis.

Ключи и пароли лежат в `.env`. Образец переменных — в `.env.example`. Файл `.env` в git не входит.

После правки `.env` контейнеры нужно пересоздать, иначе они не увидят новые значения:

```bash
docker compose up -d --force-recreate api worker
```

## Как этим пользоваться

На странице два человека не смешиваются. Заказчик открывает сайт и ставит заявку. Получатель видит только само сообщение: письмо, чат бота или уведомление в приложении ntfy.

```mermaid
flowchart LR
    visitor["Страница или POST /notifications"] --> api["API сразу отвечает 202"]
    api --> redis["Redis"]
    redis --> worker["Воркер Arq"]
    worker --> mail["Mail.ru"]
    worker --> tg["Telegram"]
    worker --> push["ntfy"]
    worker --> sms["SMS-заглушка"]
    worker --> db["PostgreSQL"]
    provider["Webhook провайдера"] --> db
```

На странице сверху четыре карточки: API, PostgreSQL, Redis и воркер. Зелёная плашка «доступен» значит, что эта часть отвечает. Ниже строка про повторы: если канал временно недоступен, сервис пробует снова через 1, 5 и 15 минут, затем заявка попадает в мёртвую очередь.

Дальше блок «Отправка».

1. Ключ API и секрет webhook уже подставлены из `.env.example`: `dev-notify-key` и `dev-webhook-secret`. Если в `.env` другие значения, впишите их.
2. Нажмите «Подключить». Подтянутся каналы и шаблоны.
3. Выберите канал и шаблон, укажите получателя и JSON с полями шаблона.
4. «Поставить в очередь». Ответ появляется сразу, со статусом `accepted`. Отправка идёт следом.

Получатель зависит от канала.

| Канал | Куда писать получателя | Что видит человек |
|---|---|---|
| Email | адрес, например `name@mail.ru` | письмо с ящика Mail.ru |
| Telegram | числовой `chat_id`, его человек получает после `/start` у бота | сообщение в чате бота |
| Push | тема ntfy, например `svcnote-emi-4k9m2qx7` | уведомление в приложении ntfy |
| SMS | телефон | ничего снаружи, только строка в журнале |

Для push на телефон установите приложение ntfy и подпишитесь на ту же тему, которую указали получателем. Сервер по умолчанию `https://ntfy.sh`. Чтобы виртуалка дошла до Telegram и ntfy, на компьютере с Happ должен быть включён TUN: иначе воркер пишет «нет соединения».

Внизу страницы блок «История»: сколько всего заявок, сколько писем открыто, сколько SMS доставлено и сколько лежит в мёртвой очереди. В таблице видны время, канал, получатель и статус.

Кнопки у строки:

- «Доставлено» и «Открыто» записывают событие провайдера. Счётчики сверху меняются от этих событий.
- «Отказ» ставит статус `bounced`.
- «Разобрать снова» возвращает заявку из мёртвой очереди в отправку.

Галочка «Сымитировать сбой провайдера» нужна, чтобы увидеть повтор, не ломая почту и бота.

## Статусы заявки

```mermaid
stateDiagram-v2
    [*] --> accepted: POST /notifications
    accepted --> sending: воркер взял задачу
    sending --> sent: провайдер принял
    sending --> retry: временная ошибка
    retry --> sending: пауза прошла
    sending --> dead: попытки кончились или ошибка постоянная
    dead --> accepted: Разобрать снова
    sent --> delivered: webhook
    delivered --> opened: webhook
    sent --> bounced: webhook
```

Первая отправка идёт сразу. После неудачи паузы такие: 60, 300 и 900 секунд. Их можно поменять в `NOTIFICATION_RETRY_SECONDS`. Неверный пароль почты, неверный токен бота и неизвестный адрес повторно не шлются: это постоянная ошибка, заявка сразу становится `dead`.

## Каналы

Почта ходит на `smtp.mail.ru`, порт 465, SSL. Пароль в `SMTP_PASSWORD` — это пароль для внешнего приложения Mail, тип «Только отправка писем в Почте», а не пароль от входа в ящик. `SMTP_FROM` по умолчанию совпадает с `SMTP_USER`.

Telegram ходит в Bot API. Токен создаёт [@BotFather](https://t.me/BotFather) командой `/newbot` и кладётся в `TELEGRAM_BOT_TOKEN`. Получатель — `chat.id` из `getUpdates`, после того как человек нажал Start у бота.

Push ходит в ntfy. Адрес сервера — `NTFY_SERVER`.

Лимиты, условная стоимость и режим канала лежат в таблице `channel_policies` и видны в `GET /channels`.

## API

Все маршруты ниже, кроме `GET /`, `GET /health` и webhook, ждут заголовок `X-API-Key`.

Принять заявку:

```bash
curl -X POST http://localhost:8000/notifications \
  -H "Content-Type: application/json" \
  -H "X-API-Key: dev-notify-key" \
  -d '{"channel":"telegram","recipient":"944691626","template_id":"telegram_plain","data":{"text":"Проверка"}}'
```

Ответ `202` и заголовок `Location` приходят сразу. Поле `idempotent: true` значит, что заявка с таким `idempotency_key` уже была, и вторая отправка не создаётся.

Журнал и одна заявка:

```bash
curl -H "X-API-Key: dev-notify-key" "http://localhost:8000/notifications?limit=20"
curl -H "X-API-Key: dev-notify-key" http://localhost:8000/notifications/<id>
```

Событие провайдера. Заголовок здесь другой: `X-Webhook-Secret`.

```bash
curl -X POST http://localhost:8000/webhooks/provider \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: dev-webhook-secret" \
  -d '{"notification_id":"<id>","status":"opened"}'
```

Допустимые статусы события: `delivered`, `opened`, `bounced`.

Остальные маршруты: `GET /stats`, `GET /templates`, `POST /templates`, `GET /channels`, `POST /notifications/<id>/replay`, `GET /health`.

`GET /health` без ключа. Он показывает Postgres, Redis, воркер и то, настроены ли почта и Telegram. Пока воркер не прислал heartbeat, ответ будет `503`.

## Шаблоны

В базе сразу есть пять шаблонов.

| id | Канал | Что подставляется |
|---|---|---|
| `email_order` | email | `name`, `order_id`, `status` |
| `email_plain` | email | `subject`, `text` |
| `sms_plain` | sms | `text` |
| `push_plain` | push | `text` |
| `telegram_plain` | telegram | `text` |

Поля в фигурных скобках. Лишнего доступа к атрибутам нет: `{name.__class__}` отклоняется. Свой шаблон можно добавить через `POST /templates`.

## Проверки

Правила получателей, шаблонов, повторов и webhook покрыты тестами:

```bash
python3 -m unittest tests.test_domain
```
