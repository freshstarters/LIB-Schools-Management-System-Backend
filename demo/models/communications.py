"""Announcements, SMS Wallet, ledger transactions, and parent inquiry threads."""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models


class Announcement(models.Model):
    class AudienceType(models.TextChoices):
        ALL_CAMPUS = "all_campus", "All Campus"
        PARENTS_ONLY = "parents_only", "Parents Only"
        TEACHERS_ONLY = "teachers_only", "Teachers Only"
        STUDENTS_ONLY = "students_only", "Students Only"
        CAMPUS = "campus", "Specific Campus"
        DIVISION = "division", "Specific Division"
        GRADE = "grade", "Specific Grade"
        WAEC_CANDIDATES = "waec_candidates", "WAEC Candidates"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        SCHEDULED = "SCHEDULED", "Scheduled"
        PUBLISHED = "PUBLISHED", "Published"
        ARCHIVED = "ARCHIVED", "Archived"

    class Channel(models.TextChoices):
        IN_APP = "IN_APP", "In-App"
        EMAIL = "EMAIL", "Email"
        SMS = "SMS", "SMS"
        WHATSAPP = "WHATSAPP", "WhatsApp"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    body = models.TextField()
    audience_type = models.CharField(
        max_length=24,
        choices=AudienceType.choices,
        default=AudienceType.ALL_CAMPUS,
    )
    target_campus = models.ForeignKey(
        "demo.Campus",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="announcements",
    )
    target_division = models.ForeignKey(
        "demo.Division",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="announcements",
    )
    target_grade = models.ForeignKey(
        "demo.GradeLevel",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="announcements",
    )
    channels = models.JSONField(default=list)
    whatsapp_template_name = models.CharField(max_length=120, blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    scheduled_for = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    estimated_sms_recipients = models.PositiveIntegerField(default=0)
    estimated_sms_segments = models.PositiveSmallIntegerField(default=1)
    estimated_sms_cost_lrd = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    actual_sms_sent = models.PositiveIntegerField(default=0)
    actual_sms_cost_lrd = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="demo_announcements_created",
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="demo_announcements_published",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-published_at", "-created_at"]

    def __str__(self):
        return f"{self.title} ({self.status})"


class SmsWallet(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    singleton = models.BooleanField(default=True, editable=False, unique=True)
    balance_lrd = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    unit_cost_lrd = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("15.00"),
    )
    sender_id = models.CharField(max_length=16, blank=True, default="")
    allow_platform_credit_override = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"SmsWallet LRD {self.balance_lrd}"


class SmsWalletTransaction(models.Model):
    class TransactionType(models.TextChoices):
        TOPUP = "TOPUP", "Top Up"
        DISPATCH_DEBIT = "DISPATCH_DEBIT", "Dispatch Debit"
        REFUND = "REFUND", "Refund"

    class PaymentMethod(models.TextChoices):
        LONESTAR_MTN_MOMO = "lonestar_mtn_momo", "Lonestar MTN MoMo"
        ORANGE_MONEY = "orange_money", "Orange Money"
        BANK_DEPOSIT = "bank_deposit", "Bank Deposit"
        CASH = "cash", "Cash"
        SYSTEM = "system", "System"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wallet = models.ForeignKey(
        SmsWallet,
        on_delete=models.CASCADE,
        related_name="transactions",
    )
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices,
    )
    amount_lrd = models.DecimalField(max_digits=12, decimal_places=2)
    balance_after_lrd = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(
        max_length=24,
        choices=PaymentMethod.choices,
        default=PaymentMethod.SYSTEM,
    )
    reference = models.CharField(max_length=120, blank=True, default="")
    note = models.CharField(max_length=240, blank=True, default="")
    announcement = models.ForeignKey(
        Announcement,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="wallet_transactions",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="demo_sms_wallet_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.transaction_type} {self.amount_lrd}"


class ParentInquiry(models.Model):
    class Category(models.TextChoices):
        ACADEMIC = "academic", "Academic"
        FEES_CLEARANCE = "fees_clearance", "Fees & Clearance"
        WELFARE = "welfare", "Welfare"
        TRANSPORT = "transport", "Transport"
        GENERAL = "general", "General"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_REVIEW = "in_review", "In Review"
        RESOLVED = "resolved", "Resolved"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    guardian = models.ForeignKey(
        "demo.GuardianProfile",
        on_delete=models.CASCADE,
        related_name="inquiries",
    )
    student = models.ForeignKey(
        "demo.Student",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="parent_inquiries",
    )
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.GENERAL,
    )
    subject = models.CharField(max_length=200)
    body = models.TextField()
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
    )
    staff_reply = models.TextField(blank=True, default="")
    replied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="replied_parent_inquiries",
    )
    is_unread_by_staff = models.BooleanField(default=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_parent_inquiries",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-created_at"]

    def __str__(self):
        return f"{self.subject} ({self.status})"


class ParentInquiryReply(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    inquiry = models.ForeignKey(
        ParentInquiry,
        on_delete=models.CASCADE,
        related_name="replies",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="parent_inquiry_replies",
    )
    author_role = models.CharField(max_length=32, blank=True, default="")
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Reply {self.inquiry_id} {self.created_at}"
