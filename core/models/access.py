"""Roles, invite and reset tokens, idempotency, and mail delivery status.

These rows stay on the default database. They are not school-domain records.
"""

import uuid

from django.core.exceptions import ValidationError
from django.db import models

from core.models.platform import User


class RoleMembership(models.Model):
    """One granted role. An account may hold several. Campus is optional."""

    class Role(models.TextChoices):
        PLATFORM_SUPER_ADMIN = "platform_super_admin"
        PRINCIPAL = "principal"
        VICE_PRINCIPAL_INSTRUCTION = "vice_principal_instruction"
        VICE_PRINCIPAL_STUDENT_AFFAIRS = "vice_principal_student_affairs"
        VICE_PRINCIPAL_ADMINISTRATION = "vice_principal_administration"
        REGISTRAR = "registrar"
        BUSINESS_MANAGER = "business_manager"
        TEACHER = "teacher"
        SUPPORT_STAFF = "support_staff"
        PARENT = "parent"
        STUDENT = "student"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=32, choices=Role.choices)
    campus_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "role"],
                name="one_role_membership_per_user",
            )
        ]
        ordering = ["role"]

    def __str__(self):
        return f"{self.user_id} {self.role}"

    def clean(self):
        super().clean()
        user = self.user
        platform = self.role == self.Role.PLATFORM_SUPER_ADMIN
        if platform:
            if user.app_scope != User.AppScope.CORE or user.school_id:
                raise ValidationError(
                    {"role": "Platform super admin belongs on a platform account."}
                )
            return
        if user.app_scope == User.AppScope.CORE and user.school_id is None:
            raise ValidationError(
                {"role": "A platform account cannot hold a school role."}
            )

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class InviteToken(models.Model):
    """Single-use invite. Only the SHA-256 hash is stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="invite_tokens",
    )
    role = models.CharField(max_length=32, choices=RoleMembership.Role.choices)
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user_id} {self.role}"


class PasswordResetToken(models.Model):
    """Single-use password reset. Only the SHA-256 hash is stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="password_reset_tokens",
    )
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user_id} {self.created_at}"


class IdempotencyRecord(models.Model):
    """Stored response for one Idempotency-Key. Kept for seven days."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="idempotency_records",
    )
    app_scope = models.CharField(max_length=8)
    key = models.CharField(max_length=64)
    request_hash = models.CharField(max_length=64)
    status_code = models.PositiveSmallIntegerField()
    response_body = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "app_scope", "key"],
                name="one_idempotency_key_per_user",
            )
        ]

    def __str__(self):
        return f"{self.user_id} {self.key}"


class NotificationLog(models.Model):
    """Delivery status for one transactional message. The body is not stored."""

    class Channel(models.TextChoices):
        EMAIL = "email"
        SMS = "sms"
        WHATSAPP = "whatsapp"

    class Status(models.TextChoices):
        QUEUED = "QUEUED"
        SENT = "SENT"
        DELIVERED = "DELIVERED"
        FAILED = "FAILED"
        UNCONFIGURED = "UNCONFIGURED"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notification_logs",
    )
    channel = models.CharField(max_length=16, choices=Channel.choices)
    status = models.CharField(max_length=16, choices=Status.choices)
    recipient = models.CharField(max_length=254, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    provider = models.CharField(max_length=32, blank=True, default="")
    provider_message_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
    )
    error_message = models.CharField(max_length=255, blank=True, default="")
    app_scope = models.CharField(max_length=8, blank=True, default="")
    reference_type = models.CharField(max_length=32, blank=True, default="")
    reference_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.channel} {self.status}"


class AuditEventQuerySet(models.QuerySet):
    def update(self, **kwargs):
        # Allow Django's on_delete=SET_NULL cascade when a User is deleted.
        if set(kwargs.keys()) == {"actor"} and kwargs.get("actor") is None:
            return super().update(**kwargs)
        raise ValueError("AuditEvent records are immutable and cannot be updated.")

    def delete(self):
        raise ValueError("AuditEvent records are immutable and cannot be deleted.")


class AuditEvent(models.Model):
    """Immutable record of one sensitive write. No update or delete API."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
    )
    actor_name = models.CharField(max_length=160, blank=True)
    role = models.CharField(max_length=32, blank=True)
    campus_id = models.UUIDField(null=True, blank=True)
    app_scope = models.CharField(max_length=8, blank=True)
    module = models.CharField(max_length=64, blank=True)
    entity_type = models.CharField(max_length=64)
    entity_id = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=120)
    before_json = models.JSONField(null=True, blank=True)
    after_json = models.JSONField(null=True, blank=True)
    headline = models.CharField(max_length=240, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("AuditEvent records are immutable and cannot be updated.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("AuditEvent records are immutable and cannot be deleted.")

    def __str__(self):
        return f"{self.action} {self.entity_type} {self.created_at}"
