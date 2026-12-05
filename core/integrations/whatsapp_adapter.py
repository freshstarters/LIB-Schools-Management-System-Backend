"""Fail-closed Meta WhatsApp Business Cloud API adapter."""

import logging

import requests
from django.conf import settings

from core.models.access import NotificationLog

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10
GRAPH_API_VERSION = "v21.0"


def whatsapp_configured():
    """Return True when all Meta WhatsApp Business Cloud API credentials are present."""
    return bool(
        str(getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "") or "").strip()
        and str(getattr(settings, "WHATSAPP_ACCESS_TOKEN", "") or "").strip()
        and str(getattr(settings, "WHATSAPP_VERIFY_TOKEN", "") or "").strip()
    )


def default_whatsapp_template():
    """Return configured default WhatsApp template name."""
    configured = str(getattr(settings, "WHATSAPP_DEFAULT_TEMPLATE", "") or "").strip()
    return configured or "school_announcement"


def send_whatsapp(
    *,
    recipient,
    template_name=None,
    body_params=None,
    subject="",
    language_code="en_US",
    user=None,
    app_scope="",
    reference_type="",
    reference_id="",
):
    """Send a WhatsApp template message. Fails closed when credentials are absent."""
    if not whatsapp_configured():
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.UNCONFIGURED,
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )

    phone_number_id = str(getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "") or "").strip()
    access_token = str(getattr(settings, "WHATSAPP_ACCESS_TOKEN", "") or "").strip()
    resolved_template = str(template_name or "").strip() or default_whatsapp_template()
    to_number = _normalize_whatsapp_number(recipient)
    if not to_number:
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.FAILED,
            error_message="Missing WhatsApp recipient number.",
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )

    template_payload = {
        "name": resolved_template,
        "language": {"code": language_code},
    }
    if resolved_template != "hello_world" and body_params:
        template_payload["components"] = [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": str(param)[:1024]}
                    for param in body_params
                ],
            }
        ]

    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages"
    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={
                "messaging_product": "whatsapp",
                "to": to_number,
                "type": "template",
                "template": template_payload,
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"WhatsApp HTTP {response.status_code}")
        data = response.json() if response.content else {}
        messages = data.get("messages") if isinstance(data, dict) else None
        message_id = ""
        if isinstance(messages, list) and messages and isinstance(messages[0], dict):
            message_id = str(messages[0].get("id") or "")
    except Exception as exc:
        logger.warning("whatsapp delivery failed recipient=%s", recipient)
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.FAILED,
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
        provider_message_id=message_id,
        app_scope=app_scope,
        reference_type=reference_type,
        reference_id=reference_id,
    )


def _normalize_whatsapp_number(phone):
    raw = str(phone or "").strip()
    if not raw:
        return ""
    return "".join(ch for ch in raw if ch.isdigit())


def _record(
    *,
    user,
    recipient,
    subject,
    status,
    provider_message_id="",
    error_message="",
    app_scope="",
    reference_type="",
    reference_id="",
):
    return NotificationLog.objects.create(
        user=user,
        channel=NotificationLog.Channel.WHATSAPP,
        status=status,
        recipient=(recipient or "")[:254],
        subject=(subject or "")[:200],
        provider="meta_whatsapp",
        provider_message_id=(provider_message_id or "")[:128],
        error_message=(error_message or "")[:255],
        app_scope=(app_scope or "")[:8],
        reference_type=(reference_type or "")[:32],
        reference_id=str(reference_id or "")[:64],
    )
