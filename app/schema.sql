CREATE TABLE IF NOT EXISTS channel_policies (
    channel TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    mode TEXT NOT NULL,
    rate_limit_per_minute INTEGER NOT NULL,
    cost_units DOUBLE PRECISION NOT NULL,
    failure_probability DOUBLE PRECISION NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS notification_templates (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL REFERENCES channel_policies (channel),
    subject TEXT,
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS notification_logs (
    id UUID PRIMARY KEY,
    idempotency_key TEXT,
    channel TEXT NOT NULL,
    recipient TEXT NOT NULL,
    template_id TEXT NOT NULL,
    subject TEXT,
    body TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    simulate_failure BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    provider_message_id TEXT,
    next_attempt_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ,
    delivered_at TIMESTAMPTZ,
    opened_at TIMESTAMPTZ,
    CONSTRAINT notification_logs_status_chk CHECK (
        status IN (
            'accepted', 'sending', 'sent', 'retry', 'dead',
            'delivered', 'opened', 'bounced'
        )
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS notification_logs_idempotency_key_uq
    ON notification_logs (idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS notification_logs_created_idx
    ON notification_logs (created_at DESC);

INSERT INTO channel_policies (
    channel, title, mode, rate_limit_per_minute, cost_units, failure_probability
) VALUES
    ('email', 'Email через SMTP Mail.ru', 'live', 30, 0.10, 0),
    ('sms', 'SMS, локальная заглушка', 'stub', 10, 1.50, 0),
    ('push', 'Push через ntfy', 'live', 60, 0, 0),
    ('telegram', 'Telegram Bot API', 'live', 20, 0, 0)
ON CONFLICT (channel) DO NOTHING;

INSERT INTO notification_templates (id, channel, subject, body) VALUES
    (
        'email_order',
        'email',
        'Заказ {order_id}',
        E'Здравствуйте, {name}.\nСтатус заказа {order_id}: {status}.'
    ),
    (
        'email_plain',
        'email',
        '{subject}',
        '{text}'
    ),
    ('sms_plain', 'sms', NULL, '{text}'),
    ('push_plain', 'push', 'Уведомление', '{text}'),
    ('telegram_plain', 'telegram', NULL, '{text}')
ON CONFLICT (id) DO NOTHING;

UPDATE channel_policies
SET title = 'Push через ntfy', mode = 'live'
WHERE channel = 'push';

UPDATE notification_templates
SET subject = 'Уведомление', body = '{text}'
WHERE id = 'push_plain';
