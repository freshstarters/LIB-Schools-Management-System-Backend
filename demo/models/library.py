"""Library catalog books."""

import uuid

from django.db import models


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
            )
        ]

    def __str__(self):
        return f"{self.code} {self.title}"
