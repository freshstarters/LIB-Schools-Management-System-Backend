"""Admissions applicants for the Gojo pipeline."""

import uuid

from django.db import models


class AdmissionApplicant(models.Model):
    class Stage(models.TextChoices):
        INQUIRY = "inquiry", "Inquiry"
        APPLICATION = "application", "Application Submitted"
        PLACEMENT_TEST = "placement_test", "Placement Test"
        ACCEPTED = "accepted", "Accepted"
        ENROLLED = "enrolled", "Enrolled"
        WAITLISTED = "waitlisted", "Waitlisted"
        DECLINED = "declined", "Declined"

    class Gender(models.TextChoices):
        FEMALE = "female", "Female"
        MALE = "male", "Male"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    full_name = models.CharField(max_length=160)
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=16, choices=Gender.choices)
    target_campus = models.ForeignKey(
        "demo.Campus",
        on_delete=models.PROTECT,
        related_name="applicants",
    )
    target_grade = models.ForeignKey(
        "demo.GradeLevel",
        on_delete=models.PROTECT,
        related_name="applicants",
    )
    previous_school = models.CharField(max_length=200, blank=True)
    guardian_name = models.CharField(max_length=160)
    guardian_phone = models.CharField(max_length=20)
    stage = models.CharField(max_length=32, choices=Stage.choices, default=Stage.INQUIRY)
    placement_test_score = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    notes = models.TextField(blank=True)
    converted_student = models.ForeignKey(
        "demo.Student",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="admission_source",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.full_name
