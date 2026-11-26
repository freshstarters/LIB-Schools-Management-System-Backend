"""Celery tasks for the Gojo School demo app."""

from celery import shared_task
from django.utils import timezone

from core.integrations.transactional_email import deliver
from core.models.access import NotificationLog
from demo.models import AbsenceAlert


@shared_task(name="demo.dispatch_absence_alerts")
def dispatch_absence_alerts(alert_ids):
    """Deliver pending absence alerts. Missing SMS gateway fails closed."""
    if not alert_ids:
        return {"processed": 0}
    processed = 0
    now = timezone.now()
    rows = AbsenceAlert.objects.filter(
        pk__in=alert_ids,
        status=AbsenceAlert.Status.PENDING,
    ).select_related("guardian", "record__student", "record__session")
    for alert in rows:
        guardian = alert.guardian
        student = alert.record.student
        session = alert.record.session
        subject = f"Absence notice — {student.full_name}"
        body = (
            f"{student.full_name} was marked Absent on {session.date.isoformat()} "
            f"for their class register at Gojo Institute."
        )
        if alert.channel == AbsenceAlert.Channel.SMS:
            if not guardian.sms_consent or not guardian.phone:
                alert.status = AbsenceAlert.Status.SKIPPED
                alert.dispatched_at = now
                alert.save(update_fields=["status", "dispatched_at"])
                processed += 1
                continue
            deliver(
                recipient=guardian.phone,
                subject=subject,
                body=body,
                channel=NotificationLog.Channel.SMS,
                user=guardian.user,
            )
        elif alert.channel == AbsenceAlert.Channel.EMAIL:
            if not guardian.email_consent or not guardian.email:
                alert.status = AbsenceAlert.Status.SKIPPED
                alert.dispatched_at = now
                alert.save(update_fields=["status", "dispatched_at"])
                processed += 1
                continue
            deliver(
                recipient=guardian.email,
                subject=subject,
                body=body,
                channel=NotificationLog.Channel.EMAIL,
                user=guardian.user,
            )
        else:
            alert.status = AbsenceAlert.Status.SKIPPED
            alert.dispatched_at = now
            alert.save(update_fields=["status", "dispatched_at"])
            processed += 1
            continue
        alert.status = AbsenceAlert.Status.DISPATCHED
        alert.dispatched_at = now
        alert.save(update_fields=["status", "dispatched_at"])
        processed += 1
    return {"processed": processed}
