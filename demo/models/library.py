"""Library catalog books, circulation loans, and PDF study materials."""

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class LibraryBook(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    campus = models.ForeignKey(
        "demo.Campus",
        on_delete=models.PROTECT,
        related_name="library_books",
    )
    code = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    author = models.CharField(max_length=160, blank=True)
    subject = models.CharField(max_length=120, blank=True)
    grade_level = models.ForeignKey(
        "demo.GradeLevel",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="library_books",
    )
    total_copies = models.PositiveSmallIntegerField(default=1)
    available_copies = models.PositiveSmallIntegerField(default=1)
    shelf_location = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title", "code"]
        constraints = [
            models.UniqueConstraint(
                fields=["campus", "code"],
                name="one_library_book_code_per_campus",
            ),
            models.CheckConstraint(
                condition=models.Q(available_copies__lte=models.F("total_copies")),
                name="library_book_available_lte_total",
            ),
        ]

    def __str__(self):
        return f"{self.code} {self.title}"


class LibraryLoan(models.Model):
    class Status(models.TextChoices):
        ISSUED = "ISSUED", "Issued"
        RETURNED = "RETURNED", "Returned"
        OVERDUE = "OVERDUE", "Overdue"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    book = models.ForeignKey(
        LibraryBook,
        on_delete=models.PROTECT,
        related_name="loans",
    )
    borrower_student = models.ForeignKey(
        "demo.Student",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="library_loans",
    )
    borrower_staff = models.ForeignKey(
        "demo.StaffProfile",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="library_loans",
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="issued_library_loans",
    )
    issued_at = models.DateTimeField(default=timezone.now)
    due_date = models.DateField()
    returned_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ISSUED,
    )
    notes = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issued_at", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(borrower_student__isnull=False)
                        & models.Q(borrower_staff__isnull=True)
                    )
                    | (
                        models.Q(borrower_student__isnull=True)
                        & models.Q(borrower_staff__isnull=False)
                    )
                ),
                name="library_loan_single_borrower_xor",
            )
        ]

    def __str__(self):
        return f"{self.book_id} ({self.status})"


class LibraryMaterial(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    subject = models.ForeignKey(
        "demo.Subject",
        on_delete=models.PROTECT,
        related_name="library_materials",
    )
    grade_level = models.ForeignKey(
        "demo.GradeLevel",
        on_delete=models.PROTECT,
        related_name="library_materials",
    )
    department = models.ForeignKey(
        "demo.Department",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="library_materials",
    )
    pdf_file = models.FileField(upload_to="library/materials/")
    original_filename = models.CharField(max_length=255, blank=True, default="")
    file_size = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="uploaded_library_materials",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "title"]

    def __str__(self):
        return self.title
