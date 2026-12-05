"""Tests for fail-closed Email, SMS, WhatsApp adapters, webhook, and phone reset."""

import json
import uuid
from unittest.mock import MagicMock, patch

from django.core import mail
from django.test import TestCase, override_settings

from core.integrations.email_adapter import send_email
from core.integrations.sms_adapter import send_sms, sms_configured, sms_segment_count
from core.integrations.whatsapp_adapter import send_whatsapp, whatsapp_configured
from core.models import NotificationLog, RoleMembership, User
from core.tests.test_auth import PASSWORD, post_json

RESET_URL = "/api/demo/v1/auth/password-reset/request/"


def _mock_response(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = json.dumps(payload or {}).encode("utf-8")
    resp.json.return_value = payload or {}
    return resp


class NotificationAdaptersTests(TestCase):
    @override_settings(
        DEBUG=False,
        EMAIL_CONFIGURED=False,
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_email_adapter_fails_closed_when_unconfigured(self):
        log = send_email(
            recipient="parent@gojo.test",
            subject="Fee Notice",
            body="Body text",
            app_scope="demo",
        )
        self.assertEqual(log.status, NotificationLog.Status.UNCONFIGURED)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(
        DEBUG=False,
        EMAIL_CONFIGURED=True,
        DEFAULT_FROM_EMAIL="noreply@gojo.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_email_adapter_sends_when_configured(self):
        log = send_email(
            recipient="parent@gojo.test",
            subject="Fee Notice",
            body="Body text",
            app_scope="demo",
        )
        self.assertEqual(log.status, NotificationLog.Status.SENT)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="key-123",
        SMS_SENDER_ID="",
    )
    def test_sms_adapter_fails_closed_when_sender_id_blank(self):
        self.assertFalse(sms_configured())
        with patch("core.integrations.sms_adapter.requests.post") as mocked_post:
            log = send_sms(recipient="+231770001111", message="Hello")
        mocked_post.assert_not_called()
        self.assertEqual(log.status, NotificationLog.Status.UNCONFIGURED)

    @override_settings(
        DEBUG=True,
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="ark-key",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_sms_arkesel_uses_sandbox_in_debug(self):
        self.assertTrue(sms_configured())
        with patch(
            "core.integrations.sms_adapter.requests.post",
            return_value=_mock_response(200, {"status": "success", "data": [{"id": "ark-1"}]}),
        ) as mocked_post:
            log = send_sms(recipient="+231770001111", message="Hello parents")
        self.assertEqual(log.status, NotificationLog.Status.SENT)
        self.assertEqual(log.provider, "arkesel")
        self.assertEqual(log.provider_message_id, "ark-1")
        kwargs = mocked_post.call_args.kwargs
        self.assertTrue(kwargs["json"]["sandbox"])
        self.assertEqual(kwargs["headers"]["api-key"], "ark-key")

    @override_settings(
        DEBUG=False,
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="ark-key",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_sms_arkesel_live_when_not_debug_and_handles_http_error(self):
        with patch(
            "core.integrations.sms_adapter.requests.post",
            return_value=_mock_response(500, {"message": "upstream error"}),
        ) as mocked_post:
            log = send_sms(recipient="+231770001111", message="Hello parents")
        self.assertEqual(log.status, NotificationLog.Status.FAILED)
        self.assertNotIn("sandbox", mocked_post.call_args.kwargs["json"])

    @override_settings(
        SMS_PROVIDER="africas_talking",
        SMS_API_KEY="at-key",
        SMS_USERNAME="sandbox",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_sms_africas_talking_dispatch(self):
        with patch(
            "core.integrations.sms_adapter.requests.post",
            return_value=_mock_response(
                201,
                {"SMSMessageData": {"Recipients": [{"messageId": "ATXid_1"}]}},
            ),
        ) as mocked_post:
            log = send_sms(recipient="+231770001111", message="Hello")
        self.assertEqual(log.status, NotificationLog.Status.SENT)
        self.assertEqual(log.provider_message_id, "ATXid_1")
        self.assertIn("sandbox.africastalking.com", mocked_post.call_args.args[0])

    @override_settings(
        SMS_PROVIDER="twilio",
        SMS_API_KEY="tw-token",
        SMS_ACCOUNT_SID="AC123",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_sms_twilio_dispatch(self):
        with patch(
            "core.integrations.sms_adapter.requests.post",
            return_value=_mock_response(201, {"sid": "SM123"}),
        ):
            log = send_sms(recipient="+231770001111", message="Hello")
        self.assertEqual(log.status, NotificationLog.Status.SENT)
        self.assertEqual(log.provider_message_id, "SM123")

    def test_sms_segment_counting(self):
        self.assertEqual(sms_segment_count("A" * 160), 1)
        self.assertEqual(sms_segment_count("A" * 161), 2)
        self.assertEqual(sms_segment_count("A" * 307), 3)

    @override_settings(
        WHATSAPP_PHONE_NUMBER_ID="",
        WHATSAPP_ACCESS_TOKEN="",
        WHATSAPP_VERIFY_TOKEN="",
    )
    def test_whatsapp_fails_closed_when_unconfigured(self):
        self.assertFalse(whatsapp_configured())
        with patch("core.integrations.whatsapp_adapter.requests.post") as mocked_post:
            log = send_whatsapp(recipient="+231770001111", body_params=["Title", "Body"])
        mocked_post.assert_not_called()
        self.assertEqual(log.status, NotificationLog.Status.UNCONFIGURED)

    @override_settings(
        WHATSAPP_PHONE_NUMBER_ID="123456789",
        WHATSAPP_ACCESS_TOKEN="wa-token",
        WHATSAPP_VERIFY_TOKEN="verify-secret",
        WHATSAPP_DEFAULT_TEMPLATE="school_announcement",
    )
    def test_whatsapp_send_and_webhook_delivery_update(self):
        with patch(
            "core.integrations.whatsapp_adapter.requests.post",
            return_value=_mock_response(200, {"messages": [{"id": "wamid.abc123"}]}),
        ):
            log = send_whatsapp(
                recipient="+231770001111",
                body_params=["PTA Forum", "Friday at 9 AM"],
                app_scope="demo",
            )
        self.assertEqual(log.status, NotificationLog.Status.SENT)
        self.assertEqual(log.provider_message_id, "wamid.abc123")

        verify_ok = self.client.get(
            "/api/v1/webhooks/whatsapp/",
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "verify-secret",
                "hub.challenge": "98765",
            },
        )
        self.assertEqual(verify_ok.status_code, 200)
        self.assertEqual(verify_ok.content.decode(), "98765")

        verify_bad = self.client.get(
            "/api/v1/webhooks/whatsapp/",
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong",
                "hub.challenge": "98765",
            },
        )
        self.assertEqual(verify_bad.status_code, 403)

        callback = post_json(
            self.client,
            "/api/v1/webhooks/whatsapp/",
            {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "statuses": [
                                        {"id": "wamid.abc123", "status": "delivered"}
                                    ]
                                }
                            }
                        ]
                    }
                ]
            },
        )
        self.assertEqual(callback.status_code, 200)
        self.assertEqual(callback.json()["updated"], 1)
        log.refresh_from_db()
        self.assertEqual(log.status, NotificationLog.Status.DELIVERED)

    @override_settings(
        DEBUG=True,
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="ark-key",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_phone_reset_sends_email_and_sms_when_configured(self):
        user = User.objects.create_user(
            "reset.parent@gojo.test",
            PASSWORD,
            app_scope=User.AppScope.DEMO,
            phone="+231770998877",
            display_name="Reset Parent",
            is_active=True,
        )
        RoleMembership.objects.create(user=user, role=RoleMembership.Role.PARENT)
        with patch(
            "core.integrations.sms_adapter.requests.post",
            return_value=_mock_response(200, {"status": "success", "data": [{"id": "ark-rst"}]}),
        ):
            res = post_json(
                self.client,
                RESET_URL,
                {"login": "0770998877"},
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        sms_log = NotificationLog.objects.get(channel=NotificationLog.Channel.SMS)
        self.assertEqual(sms_log.status, NotificationLog.Status.SENT)
        self.assertEqual(sms_log.recipient, "+231770998877")
