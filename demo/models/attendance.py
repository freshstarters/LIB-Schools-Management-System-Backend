"""Daily classroom attendance sessions, records, and absence alert queue."""

import uuid

from django.conf import settings
from django.db import models


class AttendanceSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    classroom = models.ForeignKey(
        "demo.Classroom",
        on_delete=models.CASCADE,
        related_name="attendance_sessions",
    )
    date = models.DateField()
    taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attendance_sessions_taken",
    )
    locked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "classroom_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["classroom", "date"],
                name="one_attendance_session_per_classroom_date",
            )
        ]

    def __str__(self):
        return f"{self.classroom_id} {self.date}"


class AttendanceRecord(models.Model):
    class Status(models.TextChoices):
        PRESENT = "Present", "Present"
        LATE = "Late", "Late"
        ABSENT = "Absent", "Absent"
        EXCUSED = "Excused", "Excused"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        AttendanceSession,
        on_delete=models.CASCADE,
        related_name="records",
    )
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="attendance_records",
    )
    status = models.CharField(max_length=16, choices=Status.choices)
    arrival_time = models.TimeField(null=True, blank=True)
    remark = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["student__student_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "student"],
                name="one_attendance_record_per_session_student",
            )
        ]

    def __str__(self):
        return f"{self.student_id} {self.status}"


class AbsenceAlert(models.Model):
    class Channel(models.TextChoices):
        SMS = "sms", "SMS"
        EMAIL = "email", "Email"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DISPATCHED = "dispatched", "Dispatched"
        SKIPPED = "skipped", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(
        AttendanceRecord,
        on_delete=models.CASCADE,
        related_name="absence_alerts",
    )
    guardian = models.ForeignKey(
        "demo.GuardianProfile",
        on_delete=models.CASCADE,
        related_name="absence_alerts",
    )
    channel = models.CharField(max_length=8, choices=Channel.choices)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["record", "channel"],
                name="one_absence_alert_per_record_channel",
            )
        ]

    def __str__(self):
        return f"{self.channel} {self.status} {self.record_id}"
