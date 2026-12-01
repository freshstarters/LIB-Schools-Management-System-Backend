"""WAEC / WASSCE and LJHSCE candidate readiness rows."""

import uuid

from django.db import models


class WaecCandidate(models.Model):
    class ExamLevel(models.TextChoices):
        LJHSCE_G9 = "ljhsce_g9", "LJHSCE Grade 9"
        WASSCE_G12 = "wassce_g12", "WASSCE Grade 12"

    class FeeStatus(models.TextChoices):
        PAID = "paid", "Paid"
        UNPAID = "unpaid", "Unpaid"
        PARTIAL = "partial", "Partial"

    class Readiness(models.TextChoices):
        READY = "ready", "Ready"
        FEE_PENDING = "fee_pending", "Fee Pending"
        AT_RISK = "at_risk", "At Risk"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="waec_candidates",
    )
    academic_year = models.ForeignKey(
        "demo.AcademicYear",
        on_delete=models.PROTECT,
        related_name="waec_candidates",
    )
    exam_level = models.CharField(max_length=16, choices=ExamLevel.choices)
    candidate_number = models.CharField(max_length=32, blank=True)
    registered_subjects = models.JSONField(default=list, blank=True)
    lab_practical_complete = models.BooleanField(default=False)
    mock_avg = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    exam_fee_status = models.CharField(
        max_length=16,
        choices=FeeStatus.choices,
        default=FeeStatus.UNPAID,
    )
    documents_complete = models.BooleanField(default=False)
    missing_document_label = models.CharField(max_length=120, blank=True)
    readiness_status = models.CharField(
        max_length=16,
        choices=Readiness.choices,
        default=Readiness.AT_RISK,
    )
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["exam_level", "candidate_number", "student_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "academic_year"],
                name="one_waec_candidate_per_student_year",
            )
        ]

    def __str__(self):
        return f"{self.exam_level} {self.student_id}"
