"""Celery tasks for the Gojo School demo app."""

from decimal import Decimal
import csv
import io
import zipfile

from celery import shared_task
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from core.integrations.email_adapter import send_email
from core.integrations.sms_adapter import send_sms, sms_configured, sms_sender_id
from core.integrations.storage import store_private_bytes
from core.integrations.transactional_email import deliver
from core.integrations.whatsapp_adapter import send_whatsapp
from core.models.access import NotificationLog
from demo.models import (
    AbsenceAlert,
    Announcement,
    ExamClearance,
    ReportExportJob,
    SchoolConfig,
    SmsWallet,
    SmsWalletTransaction,
    Student,
)
from demo.service import grading_service as grading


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


@shared_task(name="demo.generate_bulk_report_cards")
def generate_bulk_report_cards(job_id):
    """Render all active roster report cards into a ZIP and store in private object storage."""
    from demo.service.report_service import render_student_report_card_pdf_bytes

    job = (
        ReportExportJob.objects.select_related(
            "classroom__campus",
            "classroom__academic_year",
            "classroom__grade_level",
            "classroom__department",
            "classroom__homeroom_teacher",
            "marking_period",
        )
        .filter(pk=job_id)
        .first()
    )
    if job is None:
        return {"status": "missing"}

    job.status = ReportExportJob.Status.RUNNING
    job.save(update_fields=["status", "updated_at"])

    try:
        config = SchoolConfig.objects.select_related(
            "academic_year", "active_marking_period"
        ).first()
        if config is None:
            raise RuntimeError("School settings are not configured.")

        classroom = job.classroom
        roster = list(
            Student.objects.filter(
                current_classroom=classroom,
                status__in=grading.ROSTER_STATUSES,
            ).order_by("student_code")
        )
        job.total_students = len(roster)
        job.save(update_fields=["total_students", "updated_at"])

        clearance_period = job.marking_period or config.active_marking_period
        clearances = {}
        if clearance_period is not None:
            clearances = {
                row.student_id: row.get_status_display()
                for row in ExamClearance.objects.filter(
                    student__in=roster, marking_period=clearance_period
                )
            }

        zip_buffer = io.BytesIO()
        manifest_buffer = io.StringIO()
        manifest_writer = csv.writer(manifest_buffer)
        manifest_writer.writerow(
            ["Student Code", "Full Name", "PDF File", "Exam Clearance"]
        )

        with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for index, student in enumerate(roster, start=1):
                pdf_bytes = render_student_report_card_pdf_bytes(
                    student,
                    classroom,
                    config,
                    scope=job.scope,
                    marking_period=job.marking_period,
                    locked_only=False,
                )
                pdf_name = f"{student.student_code}-{slugify(student.full_name)}.pdf"
                zf.writestr(pdf_name, pdf_bytes)
                manifest_writer.writerow(
                    [
                        student.student_code,
                        student.full_name,
                        pdf_name,
                        clearances.get(student.pk, "Unset"),
                    ]
                )
                job.processed_students = index
                job.save(update_fields=["processed_students", "updated_at"])
            zf.writestr("manifest.csv", manifest_buffer.getvalue().encode("utf-8"))

        storage_key = store_private_bytes(
            f"reports/bulk/{job.pk}/{job.file_name}",
            zip_buffer.getvalue(),
            content_type="application/zip",
        )
        job.storage_key = storage_key
        job.status = ReportExportJob.Status.COMPLETED
        job.completed_at = timezone.now()
        job.save(
            update_fields=[
                "storage_key",
                "status",
                "completed_at",
                "updated_at",
            ]
        )
        return {"status": "completed", "processed": job.processed_students}
    except Exception as exc:
        job.status = ReportExportJob.Status.FAILED
        job.error_message = str(exc)[:500]
        job.save(update_fields=["status", "error_message", "updated_at"])
        raise


@shared_task(name="demo.dispatch_announcement_notifications")
def dispatch_announcement_notifications(announcement_id, reserved_amount_lrd="0.00", segments=1):
    """Dispatch announcement notifications across Email, SMS, and WhatsApp."""
    from demo.service.communications_service import (
        ensure_sms_wallet,
        resolve_announcement_recipients,
        sms_message_text,
    )

    announcement = Announcement.objects.filter(pk=announcement_id).first()
    if announcement is None or announcement.status != Announcement.Status.PUBLISHED:
        return {"status": "skipped"}

    channels = set(announcement.channels or [])
    recipients = resolve_announcement_recipients(announcement)
    email_sent = 0
    sms_sent = 0
    whatsapp_sent = 0

    if Announcement.Channel.EMAIL in channels:
        for target in recipients["email"]:
            log = send_email(
                recipient=target["recipient"],
                subject=announcement.title,
                body=announcement.body,
                user=target["user"],
                app_scope="demo",
                reference_type="announcement",
                reference_id=str(announcement.pk),
            )
            if log.status == NotificationLog.Status.SENT:
                email_sent += 1

    if Announcement.Channel.WHATSAPP in channels:
        for target in recipients["whatsapp"]:
            log = send_whatsapp(
                recipient=target["recipient"],
                template_name=announcement.whatsapp_template_name or None,
                body_params=[announcement.title, announcement.body],
                subject=announcement.title,
                user=target["user"],
                app_scope="demo",
                reference_type="announcement",
                reference_id=str(announcement.pk),
            )
            if log.status == NotificationLog.Status.SENT:
                whatsapp_sent += 1

    if Announcement.Channel.SMS in channels:
        message_text = sms_message_text(announcement)
        wallet = ensure_sms_wallet()
        reserved = Decimal(str(reserved_amount_lrd or "0.00")).quantize(Decimal("0.01"))
        if not sms_configured():
            for target in recipients["sms"]:
                send_sms(
                    recipient=target["recipient"],
                    message=message_text,
                    subject=announcement.title,
                    user=target["user"],
                    app_scope="demo",
                    reference_type="announcement",
                    reference_id=str(announcement.pk),
                )
        else:
            sender = sms_sender_id()
            for target in recipients["sms"]:
                log = send_sms(
                    recipient=target["recipient"],
                    message=message_text,
                    subject=announcement.title,
                    sender_id=sender,
                    user=target["user"],
                    app_scope="demo",
                    reference_type="announcement",
                    reference_id=str(announcement.pk),
                )
                if log.status == NotificationLog.Status.SENT:
                    sms_sent += 1

            actual_cost = (
                Decimal(sms_sent) * Decimal(max(int(segments or 1), 1)) * wallet.unit_cost_lrd
            ).quantize(Decimal("0.01"))
            refund = (reserved - actual_cost).quantize(Decimal("0.01"))
            if refund > Decimal("0.00"):
                with transaction.atomic():
                    locked_wallet = SmsWallet.objects.select_for_update().get(singleton=True)
                    locked_wallet.balance_lrd = (
                        locked_wallet.balance_lrd + refund
                    ).quantize(Decimal("0.01"))
                    locked_wallet.save(update_fields=["balance_lrd", "updated_at"])
                    SmsWalletTransaction.objects.create(
                        wallet=locked_wallet,
                        transaction_type=SmsWalletTransaction.TransactionType.REFUND,
                        amount_lrd=refund,
                        balance_after_lrd=locked_wallet.balance_lrd,
                        payment_method=SmsWalletTransaction.PaymentMethod.SYSTEM,
                        reference=f"ANN-{str(announcement.pk)[:8].upper()}",
                        note="Refund for unsent or failed SMS recipients",
                        announcement=announcement,
                        created_by=announcement.published_by,
                    )
            announcement.actual_sms_sent = sms_sent
            announcement.actual_sms_cost_lrd = actual_cost
            announcement.save(
                update_fields=["actual_sms_sent", "actual_sms_cost_lrd", "updated_at"]
            )

    return {
        "status": "completed",
        "email_sent": email_sent,
        "sms_sent": sms_sent,
        "whatsapp_sent": whatsapp_sent,
    }


@shared_task(name="demo.publish_scheduled_announcement")
def publish_scheduled_announcement(announcement_id, expected_updated_at=None):
    """Idempotently publish a scheduled announcement when its ETA arrives."""
    from demo.service.communications_service import publish_announcement

    announcement = Announcement.objects.filter(pk=announcement_id).first()
    if announcement is None or announcement.status != Announcement.Status.SCHEDULED:
        return {"status": "ignored"}
    if expected_updated_at and announcement.updated_at.isoformat() != expected_updated_at:
        return {"status": "stale"}
    if announcement.scheduled_for and announcement.scheduled_for > timezone.now():
        return {"status": "early"}

    actor = announcement.created_by
    memberships = list(actor.memberships.all()) if actor is not None else []
    if not memberships:
        return {"status": "missing_actor"}
    publish_announcement(str(announcement.pk), memberships, actor)
    return {"status": "published"}


@shared_task(name="demo.publish_due_announcements")
def publish_due_announcements():
    """Safety-net sweep for scheduled announcements whose publish time has passed."""
    from demo.service.communications_service import publish_announcement

    now = timezone.now()
    due_rows = Announcement.objects.filter(
        status=Announcement.Status.SCHEDULED,
        scheduled_for__lte=now,
    ).select_related("created_by")
    published = 0
    for row in due_rows:
        actor = row.created_by
        memberships = list(actor.memberships.all()) if actor is not None else []
        if not memberships:
            continue
        try:
            publish_announcement(str(row.pk), memberships, actor)
            published += 1
        except Exception:
            continue
    return {"published": published}
