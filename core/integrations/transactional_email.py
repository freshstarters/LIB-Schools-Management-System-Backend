"""Backward-compatible multi-channel notification facade."""

from core.integrations.email_adapter import send_email
from core.integrations.sms_adapter import send_sms
from core.integrations.whatsapp_adapter import send_whatsapp
from core.models.access import NotificationLog


def deliver(
    *,
    recipient,
    subject,
    body,
    channel=NotificationLog.Channel.EMAIL,
    user=None,
    app_scope="",
    reference_type="",
    reference_id="",
    template_name=None,
    body_params=None,
):
    """Dispatch one notification through the matching adapter and return its status."""
    if channel == NotificationLog.Channel.EMAIL:
        log = send_email(
            recipient=recipient,
            subject=subject,
            body=body,
            user=user,
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )
        return log.status
    if channel == NotificationLog.Channel.SMS:
        log = send_sms(
            recipient=recipient,
            message=body,
            subject=subject,
            user=user,
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )
        return log.status
    if channel == NotificationLog.Channel.WHATSAPP:
        log = send_whatsapp(
            recipient=recipient,
            template_name=template_name,
            body_params=body_params,
            subject=subject,
            user=user,
            app_scope=app_scope,
            reference_type=reference_type,
            reference_id=reference_id,
        )
        return log.status
    log = NotificationLog.objects.create(
        user=user,
        recipient=(recipient or "")[:254],
        subject=(subject or "")[:200],
        channel=channel,
        status=NotificationLog.Status.UNCONFIGURED,
        app_scope=(app_scope or "")[:8],
        reference_type=(reference_type or "")[:32],
        reference_id=str(reference_id or "")[:64],
    )
    return log.status
