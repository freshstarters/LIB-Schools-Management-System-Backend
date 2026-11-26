"""Student invoices, payment receipts, and exam clearance."""

import uuid

from django.conf import settings
from django.db import models


class StudentInvoice(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PARTIAL = "partial", "Partial"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice_number = models.CharField(max_length=32, unique=True)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="invoices",
    )
    academic_year = models.ForeignKey(
        "demo.AcademicYear",
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    itemized = models.JSONField(default=dict, blank=True)
    total_lrd = models.DecimalField(max_digits=12, decimal_places=2)
    discount_lrd = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paid_lrd = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    balance_lrd = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    fx_rate_snapshot = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.invoice_number


class PaymentReceipt(models.Model):
    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        BANK_DEPOSIT = "bank_deposit", "Bank Deposit"
        LONESTAR_MTN_MOMO = "lonestar_mtn_momo", "Lonestar MTN MoMo"
        ORANGE_MONEY = "orange_money", "Orange Money"

    class Currency(models.TextChoices):
        LRD = "LRD", "LRD"
        USD = "USD", "USD"

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        VOIDED = "voided", "Voided"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    receipt_number = models.CharField(max_length=32, unique=True)
    invoice = models.ForeignKey(
        StudentInvoice,
        on_delete=models.PROTECT,
        related_name="receipts",
    )
    method = models.CharField(max_length=32, choices=Method.choices)
    reference_number = models.CharField(max_length=64, blank=True)
    tendered_currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.LRD)
    tendered_amount = models.DecimalField(max_digits=12, decimal_places=2)
    fx_rate_lrd_per_usd = models.DecimalField(max_digits=12, decimal_places=2)
    settled_amount_lrd = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.CONFIRMED)
    void_reason = models.TextField(blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="voided_receipts",
    )
    paid_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-paid_at"]

    def __str__(self):
        return self.receipt_number


class ExamClearance(models.Model):
    class Status(models.TextChoices):
        CLEARED = "cleared", "Cleared"
        CONDITIONAL = "conditional", "Conditional"
        HOLD = "hold", "Hold"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.CASCADE,
        related_name="exam_clearances",
    )
    marking_period = models.ForeignKey(
        "demo.MarkingPeriod",
        on_delete=models.CASCADE,
        related_name="exam_clearances",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.HOLD)
    is_manual_override = models.BooleanField(default=False)
    override_reason = models.TextField(blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "marking_period"],
                name="one_exam_clearance_per_student_period",
            )
        ]

    def __str__(self):
        return f"{self.student_id} {self.marking_period_id} {self.status}"
