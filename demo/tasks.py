"""Celery tasks for the Gojo School demo app."""

import csv
import io
import zipfile

from celery import shared_task
from django.utils import timezone
from django.utils.text import slugify

from core.integrations.storage import store_private_bytes
from core.integrations.transactional_email import deliver
from core.models.access import NotificationLog
from demo.models import AbsenceAlert, ExamClearance, ReportExportJob, SchoolConfig, Student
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
