"""Webhook endpoints for external messaging providers."""

import hmac

from django.conf import settings
from django.http import HttpResponse
from rest_framework.response import Response
from rest_framework.views import APIView

from core.integrations.whatsapp_adapter import whatsapp_configured
from core.models.access import NotificationLog

STATUS_MAP = {
    "sent": NotificationLog.Status.SENT,
    "delivered": NotificationLog.Status.DELIVERED,
    "read": NotificationLog.Status.DELIVERED,
    "failed": NotificationLog.Status.FAILED,
}


class WhatsAppWebhookView(APIView):
    """Meta WhatsApp Business Cloud API verification and delivery status webhook."""

    authentication_classes = []
    permission_classes = []

    def get(self, request):
        verify_token = str(getattr(settings, "WHATSAPP_VERIFY_TOKEN", "") or "").strip()
        if not verify_token:
            return Response(
                {
                    "code": "service_unavailable",
                    "detail": "WhatsApp webhook verification token is not configured.",
                },
                status=503,
            )
        mode = request.query_params.get("hub.mode", "")
        token = request.query_params.get("hub.verify_token", "")
        challenge = request.query_params.get("hub.challenge", "")
        if mode == "subscribe" and hmac.compare_digest(token, verify_token):
            return HttpResponse(challenge, content_type="text/plain", status=200)
        return Response({"code": "forbidden", "detail": "Invalid verify token."}, status=403)

    def post(self, request):
        if not whatsapp_configured():
            return Response(
                {
                    "code": "service_unavailable",
                    "detail": "WhatsApp Business API is not configured.",
                },
                status=503,
            )
        payload = request.data if isinstance(request.data, dict) else {}
        updated = 0
        for entry in payload.get("entry") or []:
            if not isinstance(entry, dict):
                continue
            for change in entry.get("changes") or []:
                if not isinstance(change, dict):
                    continue
                value = change.get("value")
                if not isinstance(value, dict):
                    continue
                for status_row in value.get("statuses") or []:
                    if not isinstance(status_row, dict):
                        continue
                    message_id = str(status_row.get("id") or "").strip()
                    raw_status = str(status_row.get("status") or "").strip().lower()
                    mapped = STATUS_MAP.get(raw_status)
                    if not message_id or not mapped:
                        continue
                    error_msg = ""
                    errors = status_row.get("errors")
                    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                        error_msg = str(
                            errors[0].get("title") or errors[0].get("message") or ""
                        )[:255]
                    fields = {"status": mapped}
                    if error_msg:
                        fields["error_message"] = error_msg
                    updated += NotificationLog.objects.filter(
                        channel=NotificationLog.Channel.WHATSAPP,
                        provider_message_id=message_id,
                    ).update(**fields)
        return Response({"received": True, "updated": updated}, status=200)
