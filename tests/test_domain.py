import unittest

from app.domain import (
    RenderError,
    WebhookRejected,
    ensure_content,
    failure_plan,
    next_delay,
    render,
    validate_recipient,
    webhook_transition,
)


class RetryTests(unittest.TestCase):
    def test_schedule_uses_each_pause_then_dead_letter(self) -> None:
        delays = (60, 300, 900)
        self.assertEqual(next_delay(1, delays), 60)
        self.assertEqual(next_delay(2, delays), 300)
        self.assertEqual(next_delay(3, delays), 900)
        self.assertIsNone(next_delay(4, delays))

    def test_permanent_error_skips_retries(self) -> None:
        self.assertEqual(failure_plan(1, (60, 300, 900), permanent=True), ("dead", None))

    def test_transient_error_waits(self) -> None:
        self.assertEqual(failure_plan(1, (60, 300, 900), permanent=False), ("retry", 60))
        self.assertEqual(failure_plan(4, (60, 300, 900), permanent=False), ("dead", None))


class TemplateTests(unittest.TestCase):
    def test_render_fills_named_fields(self) -> None:
        text = render("Здравствуйте, {name}.", {"name": "Эми"})
        self.assertEqual(text, "Здравствуйте, Эми.")

    def test_render_rejects_missing_and_unsafe_fields(self) -> None:
        with self.assertRaises(RenderError):
            render("Код {code}", {})
        with self.assertRaises(RenderError):
            render("{name.__class__}", {"name": "Эми"})

    def test_email_needs_subject_and_body(self) -> None:
        with self.assertRaises(RenderError):
            ensure_content("email", None, "текст")
        with self.assertRaises(RenderError):
            ensure_content("sms", None, "   ")


class RecipientTests(unittest.TestCase):
    def test_channels(self) -> None:
        self.assertEqual(validate_recipient("email", "a@mail.ru"), "a@mail.ru")
        self.assertEqual(validate_recipient("sms", "+7 999 000-00-00"), "+79990000000")
        self.assertEqual(validate_recipient("telegram", "123456789"), "123456789")
        self.assertEqual(
            validate_recipient("push", "svcnote-emi-4k9m2qx7"),
            "svcnote-emi-4k9m2qx7",
        )


class WebhookTests(unittest.TestCase):
    def test_open_implies_progress_from_sent(self) -> None:
        self.assertEqual(webhook_transition("sent", "delivered"), "delivered")
        self.assertEqual(webhook_transition("delivered", "opened"), "opened")
        self.assertEqual(webhook_transition("opened", "delivered"), "opened")

    def test_dead_letter_does_not_accept_provider_events(self) -> None:
        with self.assertRaises(WebhookRejected):
            webhook_transition("dead", "delivered")
        with self.assertRaises(WebhookRejected):
            webhook_transition("accepted", "opened")


if __name__ == "__main__":
    unittest.main()
