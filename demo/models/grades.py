"""Liberian 6-period gradebook entries and computed summaries."""

import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class GradeEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="grade_entries",
    )
    classroom = models.ForeignKey(
        "demo.Classroom",
        on_delete=models.CASCADE,
        related_name="grade_entries",
    )
    subject = models.ForeignKey(
        "demo.Subject",
        on_delete=models.PROTECT,
        related_name="grade_entries",
    )
    marking_period = models.ForeignKey(
        "demo.MarkingPeriod",
        on_delete=models.PROTECT,
        related_name="grade_entries",
    )
    score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    teacher_remark = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["student__student_code", "subject__sort_order"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "subject", "marking_period"],
                name="one_grade_per_student_subject_period",
            ),
            models.CheckConstraint(
                condition=models.Q(score__gte=0) & models.Q(score__lte=100),
                name="grade_score_between_0_and_100",
            ),
        ]

    def __str__(self):
        return f"{self.student_id} {self.subject_id} {self.marking_period_id}"


class SubjectSummary(models.Model):
    class Standing(models.TextChoices):
        HONOR_ROLL = "honor_roll", "Honor Roll"
        PASS = "pass", "Pass"
        FAIL = "fail", "Fail"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="subject_summaries",
    )
    classroom = models.ForeignKey(
        "demo.Classroom",
        on_delete=models.CASCADE,
        related_name="subject_summaries",
    )
    subject = models.ForeignKey(
        "demo.Subject",
        on_delete=models.CASCADE,
        related_name="subject_summaries",
    )
    sem1_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    sem2_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    yearly_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    rank = models.PositiveIntegerField(null=True, blank=True)
    standing = models.CharField(
        max_length=16,
        choices=Standing.choices,
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["subject__sort_order", "student__student_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "subject", "classroom"],
                name="one_subject_summary_per_student_subject_classroom",
            )
        ]

    def __str__(self):
        return f"{self.student_id} {self.subject_id} {self.classroom_id}"


class TermSummary(models.Model):
    class Standing(models.TextChoices):
        HONOR_ROLL = "honor_roll", "Honor Roll"
        PASS = "pass", "Pass"
        FAIL = "fail", "Fail"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="term_summaries",
    )
    classroom = models.ForeignKey(
        "demo.Classroom",
        on_delete=models.CASCADE,
        related_name="term_summaries",
    )
    sem1_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    sem2_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    yearly_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    rank = models.PositiveIntegerField(null=True, blank=True)
    standing = models.CharField(
        max_length=16,
        choices=Standing.choices,
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["student__student_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "classroom"],
                name="one_term_summary_per_student_classroom",
            )
        ]

    def __str__(self):
        return f"{self.student_id} {self.classroom_id}"


class ReportExportJob(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class Scope(models.TextChoices):
        ANNUAL = "annual", "Annual"
        SEMESTER_1 = "semester_1", "Semester 1"
        SEMESTER_2 = "semester_2", "Semester 2"
        PERIOD = "period", "Marking Period"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    classroom = models.ForeignKey(
        "demo.Classroom",
        on_delete=models.CASCADE,
        related_name="report_export_jobs",
    )
    academic_year = models.ForeignKey(
        "demo.AcademicYear",
        on_delete=models.PROTECT,
        related_name="report_export_jobs",
    )
    requested_by = models.ForeignKey(
        "core.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="report_export_jobs",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    scope = models.CharField(
        max_length=16,
        choices=Scope.choices,
        default=Scope.ANNUAL,
    )
    marking_period = models.ForeignKey(
        "demo.MarkingPeriod",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="report_export_jobs",
    )
    total_students = models.PositiveIntegerField(default=0)
    processed_students = models.PositiveIntegerField(default=0)
    storage_key = models.CharField(max_length=320, blank=True, default="")
    file_name = models.CharField(max_length=200, blank=True, default="")
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"ReportExportJob {self.pk} ({self.status})"


class PromotionDecision(models.Model):
    class Outcome(models.TextChoices):
        PROMOTED = "promoted", "Promoted"
        PROBATION = "probation", "Probation / Summer School"
        RETAINED = "retained", "Retained"
        GRADUATED = "graduated", "Graduated"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="promotion_decisions",
    )
    from_academic_year = models.ForeignKey(
        "demo.AcademicYear",
        on_delete=models.PROTECT,
        related_name="promotion_decisions_from",
    )
    to_academic_year = models.ForeignKey(
        "demo.AcademicYear",
        on_delete=models.PROTECT,
        related_name="promotion_decisions_to",
    )
    from_classroom = models.ForeignKey(
        "demo.Classroom",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotion_decisions_from",
    )
    to_classroom = models.ForeignKey(
        "demo.Classroom",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotion_decisions_to",
    )
    yearly_avg = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    recommended_outcome = models.CharField(max_length=16, choices=Outcome.choices)
    final_outcome = models.CharField(max_length=16, choices=Outcome.choices)
    is_overridden = models.BooleanField(default=False)
    override_reason = models.TextField(blank=True, default="")
    decided_by = models.ForeignKey(
        "core.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotion_decisions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "student__student_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "from_academic_year"],
                name="one_promotion_per_student_from_year",
            )
        ]

    def __str__(self):
        return f"{self.student_id} {self.from_academic_year_id} -> {self.final_outcome}"
