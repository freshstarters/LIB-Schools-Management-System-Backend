"""Fail-closed transactional email adapter."""

import logging

from django.conf import settings
from django.core.mail import send_mail

from core.models.access import NotificationLog

logger = logging.getLogger(__name__)


def email_configured():
    """Return True when SMTP configuration is present."""
    return bool(getattr(settings, "EMAIL_CONFIGURED", False))


def send_email(
    *,
    recipient,
    subject,
    body,
    user=None,
    app_scope="",
    reference_type="",
    reference_id="",
):
    """Send one email and log the delivery status. Message body is never stored."""
    if not getattr(settings, "DEBUG", False) and not email_configured():
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.UNCONFIGURED,
            provider="smtp",
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )
    try:
        send_mail(
            subject,
            body,
            getattr(settings, "DEFAULT_FROM_EMAIL", "") or "noreply@localhost",
            [recipient],
            fail_silently=False,
        )
    except Exception as exc:
        logger.warning("transactional email failed recipient=%s", recipient)
        return _record(
            user=user,
            recipient=recipient,
            subject=subject,
            status=NotificationLog.Status.FAILED,
            provider="smtp",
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
        provider="smtp",
        app_scope=app_scope,
        reference_type=reference_type,
        reference_id=reference_id,
    )


def _record(
    *,
    user,
    recipient,
    subject,
    status,
    provider="",
    error_message="",
    app_scope="",
    reference_type="",
    reference_id="",
):
    return NotificationLog.objects.create(
        user=user,
        channel=NotificationLog.Channel.EMAIL,
        status=status,
        recipient=(recipient or "")[:254],
        subject=(subject or "")[:200],
        provider=provider[:32],
        error_message=(error_message or "")[:255],
        app_scope=(app_scope or "")[:8],
        reference_type=(reference_type or "")[:32],
        reference_id=str(reference_id or "")[:64],
    )
