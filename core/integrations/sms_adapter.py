"""Fail-closed SMS adapter supporting Arkesel, Africa's Talking, and Twilio."""

import logging
import math

import requests
from django.conf import settings

from core.models.access import NotificationLog

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10
ARKESEL_SEND_URL = "https://sms.arkesel.com/api/v2/sms/send"
AT_LIVE_URL = "https://api.africastalking.com/version1/messaging"
AT_SANDBOX_URL = "https://api.sandbox.africastalking.com/version1/messaging"


def sms_provider():
    """Return normalized configured SMS provider key, or empty string."""
    raw = str(getattr(settings, "SMS_PROVIDER", "") or "").strip().lower()
    if raw in {"africastalking", "africas_talking", "africa_talking"}:
        return "africas_talking"
    if raw in {"arkesel", "twilio"}:
        return raw
    return ""


def sms_sender_id():
    """Return configured SMS sender ID with blank fallback (never hardcoded)."""
    return str(getattr(settings, "SMS_SENDER_ID", "") or "").strip()


def sms_segment_count(message):
    """Count SMS billing segments (160 chars for 1, 153 chars/segment if longer)."""
    length = len(str(message or ""))
    if length <= 160:
        return 1
    return math.ceil(length / 153)


def sms_configured():
    """Return True only when the active SMS provider has all required credentials."""
    provider = sms_provider()
    api_key = str(getattr(settings, "SMS_API_KEY", "") or "").strip()
    sender = sms_sender_id()
    if not provider or not api_key or not sender:
        return False
    if provider == "arkesel":
        return True
    if provider == "africas_talking":
        return bool(str(getattr(settings, "SMS_USERNAME", "") or "").strip())
    if provider == "twilio":
        return bool(str(getattr(settings, "SMS_ACCOUNT_SID", "") or "").strip())
    return False


def send_sms(
    *,
    recipient,
    message,
    subject="",
    sender_id=None,
    user=None,
    app_scope="",
    reference_type="",
    reference_id="",
):
    """Send one SMS via the configured provider. Fails closed when unconfigured."""
    provider = sms_provider()
    resolved_sender = str(sender_id or "").strip() or sms_sender_id()
    if not sms_configured() or not resolved_sender:
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.UNCONFIGURED,
            provider=provider,
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )

    try:
        message_id = _dispatch(provider, recipient, message, resolved_sender)
    except Exception as exc:
        logger.warning("sms delivery failed provider=%s recipient=%s", provider, recipient)
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.FAILED,
            provider=provider,
            error_message=str(exc)[:255],
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )

    return _record(
        user=user,
        recipient=recipient,
        subject=subject,
        status=NotificationLog.Status.SENT,
        provider=provider,
        provider_message_id=message_id,
        app_scope=app_scope,
        reference_type=reference_type,
        reference_id=reference_id,
    )


def _dispatch(provider, recipient, message, sender):
    if provider == "arkesel":
        return _send_arkesel(recipient, message, sender)
    if provider == "africas_talking":
        return _send_africas_talking(recipient, message, sender)
    if provider == "twilio":
        return _send_twilio(recipient, message, sender)
    raise ValueError(f"Unsupported SMS provider: {provider}")


def _send_arkesel(recipient, message, sender):
    api_key = str(getattr(settings, "SMS_API_KEY", "") or "").strip()
    payload = {
        "sender": sender[:11],
        "message": message,
        "recipients": [recipient],
    }
    if getattr(settings, "DEBUG", False):
        payload["sandbox"] = True
    response = requests.post(
        ARKESEL_SEND_URL,
        headers={
            "api-key": api_key,
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Arkesel HTTP {response.status_code}")
    data = _safe_json(response)
    if isinstance(data, dict) and data.get("status") == "error":
        raise RuntimeError(str(data.get("message") or "Arkesel error"))
    items = data.get("data") if isinstance(data, dict) else None
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return str(items[0].get("id") or "")
    return ""


def _send_africas_talking(recipient, message, sender):
    api_key = str(getattr(settings, "SMS_API_KEY", "") or "").strip()
    username = str(getattr(settings, "SMS_USERNAME", "") or "").strip()
    url = AT_SANDBOX_URL if username == "sandbox" else AT_LIVE_URL
    response = requests.post(
        url,
        headers={
            "apiKey": api_key,
            "Accept": "application/json",
        },
        data={
            "username": username,
            "to": recipient,
            "message": message,
            "from": sender,
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Africa's Talking HTTP {response.status_code}")
    data = _safe_json(response)
    recipients = (
        data.get("SMSMessageData", {}).get("Recipients", [])
        if isinstance(data, dict)
        else []
    )
    if recipients and isinstance(recipients[0], dict):
        return str(recipients[0].get("messageId") or "")
    return ""


def _send_twilio(recipient, message, sender):
    account_sid = str(getattr(settings, "SMS_ACCOUNT_SID", "") or "").strip()
    auth_token = str(getattr(settings, "SMS_API_KEY", "") or "").strip()
    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    response = requests.post(
        url,
        auth=(account_sid, auth_token),
        data={
            "From": sender,
            "To": recipient,
            "Body": message,
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Twilio HTTP {response.status_code}")
    data = _safe_json(response)
    if isinstance(data, dict):
        return str(data.get("sid") or "")
    return ""


def _safe_json(response):
    try:
        return response.json()
    except ValueError:
        return {}


def _record(
    *,
    user,
    recipient,
    subject,
    status,
    provider="",
    provider_message_id="",
    error_message="",
    app_scope="",
    reference_type="",
    reference_id="",
):
    return NotificationLog.objects.create(
        user=user,
        channel=NotificationLog.Channel.SMS,
        status=status,
        recipient=(recipient or "")[:254],
        subject=(subject or "")[:200],
        provider=(provider or "")[:32],
        provider_message_id=(provider_message_id or "")[:128],
        error_message=(error_message or "")[:255],
        app_scope=(app_scope or "")[:8],
        reference_type=(reference_type or "")[:32],
        reference_id=str(reference_id or "")[:64],
    )
