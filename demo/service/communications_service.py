"""Announcements, audience resolution, SMS Wallet ledger, and Parent Inquiries."""

from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    SUPPORT,
    TEACHER,
    VP_ADMINISTRATION,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.integrations.email_adapter import email_configured
from core.integrations.sms_adapter import (
    sms_configured,
    sms_provider,
    sms_segment_count,
    sms_sender_id,
)
from core.integrations.whatsapp_adapter import default_whatsapp_template, whatsapp_configured
from core.models.access import NotificationLog
from core.service.audit_service import write_audit_event
from demo.models import (
    Announcement,
    Campus,
    Division,
    GradeLevel,
    GuardianProfile,
    ParentInquiry,
    ParentInquiryReply,
    SmsWallet,
    SmsWalletTransaction,
    StaffProfile,
    Student,
    StudentGuardianLink,
)
from demo.service.attendance_service import ROSTER_STATUSES

ALL_SCHOOL_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
        BUSINESS_MANAGER,
        TEACHER,
        SUPPORT,
        PARENT,
        STUDENT,
    }
)
ANNOUNCEMENT_WRITE_ROLES = frozenset({PRINCIPAL, REGISTRAR, VP_ADMINISTRATION})
ANNOUNCEMENT_DELETE_ROLES = frozenset({PRINCIPAL})
WALLET_READ_ROLES = frozenset(
    {
        PRINCIPAL,
        BUSINESS_MANAGER,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
    }
)
WALLET_TOPUP_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})
LOG_READ_ROLES = WALLET_READ_ROLES
INQUIRY_ALL_STAFF_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
    }
)
INQUIRY_STAFF_ROLES = INQUIRY_ALL_STAFF_ROLES | frozenset({BUSINESS_MANAGER, TEACHER})

VALID_CHANNELS = {choice for choice, _ in Announcement.Channel.choices}
VALID_AUDIENCES = {choice for choice, _ in Announcement.AudienceType.choices}
VALID_PAYMENT_METHODS = {
    choice
    for choice, _ in SmsWalletTransaction.PaymentMethod.choices
    if choice != SmsWalletTransaction.PaymentMethod.SYSTEM
}
VALID_INQUIRY_CATEGORIES = {choice for choice, _ in ParentInquiry.Category.choices}
VALID_INQUIRY_STATUSES = {choice for choice, _ in ParentInquiry.Status.choices}


def _roles(memberships):
    return {row.role for row in memberships}


def _primary_role(memberships):
    roles = _roles(memberships)
    for role in (
        PRINCIPAL,
        BUSINESS_MANAGER,
        REGISTRAR,
        VP_ADMINISTRATION,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        SUPPORT,
        PARENT,
        STUDENT,
    ):
        if role in roles:
            return role
    return ""


def _assert_roles(memberships, allowed):
    if not _roles(memberships).intersection(allowed):
        raise PermissionDenied()


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        raise ValidationError({field: [f"Enter a valid {field.replace('_', ' ')}."]}) from None


def _parse_decimal(raw, field):
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field: ["Enter a valid amount."]}) from None
    return value.quantize(Decimal("0.01"))


def _audit(
    *,
    actor,
    memberships,
    action,
    entity_type,
    entity_id="",
    before_json=None,
    after_json=None,
    headline="",
):
    write_audit_event(
        actor=actor,
        role=_primary_role(memberships),
        app_scope="demo",
        module="announcements",
        entity_type=entity_type,
        entity_id=str(entity_id),
        action=action,
        before_json=before_json,
        after_json=after_json,
        headline=headline,
    )


def ensure_sms_wallet():
    """Return the singleton Gojo School SMS wallet, creating it if absent."""
    wallet, _ = SmsWallet.objects.get_or_create(
        singleton=True,
        defaults={
            "balance_lrd": Decimal("0.00"),
            "unit_cost_lrd": Decimal("15.00"),
            "sender_id": sms_sender_id(),
        },
    )
    return wallet


def wallet_transaction_payload(tx):
    return {
        "id": str(tx.pk),
        "transaction_type": tx.transaction_type,
        "amount_lrd": float(tx.amount_lrd),
        "balance_after_lrd": float(tx.balance_after_lrd),
        "payment_method": tx.payment_method,
        "reference": tx.reference,
        "note": tx.note,
        "announcement_id": str(tx.announcement_id) if tx.announcement_id else None,
        "created_by_name": tx.created_by.display_name if tx.created_by else "System",
        "created_at": tx.created_at.isoformat(),
    }


def wallet_payload(wallet, *, include_transactions=True):
    payload = {
        "balance_lrd": float(wallet.balance_lrd),
        "unit_cost_lrd": float(wallet.unit_cost_lrd),
        "sender_id": sms_sender_id(),
        "allow_platform_credit_override": bool(wallet.allow_platform_credit_override),
        "sms_configured": sms_configured(),
        "sms_provider": sms_provider() or None,
        "whatsapp_configured": whatsapp_configured(),
        "whatsapp_default_template": default_whatsapp_template(),
        "email_configured": email_configured(),
        "updated_at": wallet.updated_at.isoformat(),
    }
    if include_transactions:
        rows = wallet.transactions.select_related("created_by")[:40]
        payload["transactions"] = [wallet_transaction_payload(row) for row in rows]
    return payload


def get_sms_wallet(memberships):
    _assert_roles(memberships, WALLET_READ_ROLES)
    wallet = ensure_sms_wallet()
    return wallet_payload(wallet, include_transactions=True)


def update_sms_wallet(data, memberships, actor):
    _assert_roles(memberships, WALLET_TOPUP_ROLES)
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})
    wallet = ensure_sms_wallet()
    before = {
        "unit_cost_lrd": float(wallet.unit_cost_lrd),
        "allow_platform_credit_override": bool(wallet.allow_platform_credit_override),
    }
    updated_fields = []
    if "unit_cost_lrd" in data:
        unit_cost = _parse_decimal(data["unit_cost_lrd"], "unit_cost_lrd")
        if unit_cost <= Decimal("0.00"):
            raise ValidationError({"unit_cost_lrd": ["Unit cost must be greater than zero."]})
        wallet.unit_cost_lrd = unit_cost
        updated_fields.append("unit_cost_lrd")
    if "allow_platform_credit_override" in data:
        wallet.allow_platform_credit_override = bool(data["allow_platform_credit_override"])
        updated_fields.append("allow_platform_credit_override")
    if updated_fields:
        wallet.save(update_fields=[*updated_fields, "updated_at"])
        _audit(
            actor=actor,
            memberships=memberships,
            action="sms_wallet_update",
            entity_type="SmsWallet",
            entity_id=wallet.pk,
            before_json=before,
            after_json={
                "unit_cost_lrd": float(wallet.unit_cost_lrd),
                "allow_platform_credit_override": bool(wallet.allow_platform_credit_override),
            },
            headline=f"Updated SMS Wallet settings (LRD {wallet.unit_cost_lrd}/SMS)",
        )
    return wallet_payload(wallet, include_transactions=True)


def topup_sms_wallet(data, memberships, actor):
    _assert_roles(memberships, WALLET_TOPUP_ROLES)
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})
    amount = _parse_decimal(data.get("amount_lrd"), "amount_lrd")
    if amount <= Decimal("0.00"):
        raise ValidationError({"amount_lrd": ["Top-up amount must be greater than zero."]})
    method = str(data.get("payment_method") or "lonestar_mtn_momo").strip()
    if method not in VALID_PAYMENT_METHODS:
        raise ValidationError({"payment_method": ["Choose a valid payment method."]})
    reference = str(data.get("reference") or "").strip()
    if not reference:
        raise ValidationError({"reference": ["Enter a payment or receipt reference."]})
    note = str(data.get("note") or "").strip()[:240]

    ensure_sms_wallet()
    with transaction.atomic():
        wallet = SmsWallet.objects.select_for_update().get(singleton=True)
        before_balance = float(wallet.balance_lrd)
        wallet.balance_lrd = (wallet.balance_lrd + amount).quantize(Decimal("0.01"))
        wallet.sender_id = sms_sender_id()
        wallet.save(update_fields=["balance_lrd", "sender_id", "updated_at"])
        tx = SmsWalletTransaction.objects.create(
            wallet=wallet,
            transaction_type=SmsWalletTransaction.TransactionType.TOPUP,
            amount_lrd=amount,
            balance_after_lrd=wallet.balance_lrd,
            payment_method=method,
            reference=reference[:120],
            note=note,
            created_by=actor,
        )
        _audit(
            actor=actor,
            memberships=memberships,
            action="sms_wallet_topup",
            entity_type="SmsWallet",
            entity_id=wallet.pk,
            before_json={"balance_lrd": before_balance},
            after_json={
                "balance_lrd": float(wallet.balance_lrd),
                "amount_lrd": float(amount),
                "reference": tx.reference,
            },
            headline=f"Topped up SMS Wallet by LRD {amount:,.2f} ({tx.reference})",
        )
    return wallet_payload(wallet, include_transactions=True)


def _audience_students_queryset(announcement):
    qs = Student.objects.filter(status__in=ROSTER_STATUSES).select_related(
        "campus",
        "current_classroom__grade_level__division",
    )
    if announcement.audience_type == Announcement.AudienceType.CAMPUS and announcement.target_campus_id:
        qs = qs.filter(campus_id=announcement.target_campus_id)
    elif announcement.audience_type == Announcement.AudienceType.DIVISION and announcement.target_division_id:
        qs = qs.filter(current_classroom__grade_level__division_id=announcement.target_division_id)
    elif announcement.audience_type == Announcement.AudienceType.GRADE and announcement.target_grade_id:
        qs = qs.filter(current_classroom__grade_level_id=announcement.target_grade_id)
    elif announcement.audience_type == Announcement.AudienceType.WAEC_CANDIDATES:
        qs = qs.filter(is_waec_candidate=True)
    return qs


def resolve_announcement_recipients(announcement):
    """Return deduplicated recipient lists for email, sms, and whatsapp channels."""
    audience = announcement.audience_type
    guardians = GuardianProfile.objects.none()
    staff = StaffProfile.objects.none()
    students = Student.objects.none()

    if audience == Announcement.AudienceType.ALL_CAMPUS:
        guardians = GuardianProfile.objects.filter(status=GuardianProfile.Status.ACTIVE)
        staff = StaffProfile.objects.filter(employment_status=StaffProfile.EmploymentStatus.ACTIVE)
        students = Student.objects.filter(status__in=ROSTER_STATUSES)
    elif audience == Announcement.AudienceType.PARENTS_ONLY:
        guardians = GuardianProfile.objects.filter(status=GuardianProfile.Status.ACTIVE)
    elif audience == Announcement.AudienceType.TEACHERS_ONLY:
        staff = StaffProfile.objects.filter(
            employment_status=StaffProfile.EmploymentStatus.ACTIVE,
            role=StaffProfile.Role.TEACHER,
        )
    elif audience == Announcement.AudienceType.STUDENTS_ONLY:
        students = Student.objects.filter(status__in=ROSTER_STATUSES)
    elif audience in {
        Announcement.AudienceType.CAMPUS,
        Announcement.AudienceType.DIVISION,
        Announcement.AudienceType.GRADE,
        Announcement.AudienceType.WAEC_CANDIDATES,
    }:
        students = _audience_students_queryset(announcement)
        guardian_ids = StudentGuardianLink.objects.filter(
            student__in=students,
            guardian__status=GuardianProfile.Status.ACTIVE,
        ).values_list("guardian_id", flat=True)
        guardians = GuardianProfile.objects.filter(pk__in=guardian_ids)
        if audience == Announcement.AudienceType.CAMPUS and announcement.target_campus_id:
            staff = StaffProfile.objects.filter(
                employment_status=StaffProfile.EmploymentStatus.ACTIVE,
                campus_id=announcement.target_campus_id,
            )
        elif audience == Announcement.AudienceType.DIVISION and announcement.target_division_id:
            staff = StaffProfile.objects.filter(
                employment_status=StaffProfile.EmploymentStatus.ACTIVE,
                division_id=announcement.target_division_id,
            )

    email_recipients = []
    seen_emails = set()
    sms_recipients = []
    seen_sms = set()
    whatsapp_recipients = []
    seen_wa = set()

    def _add_email(address, user):
        clean = (address or "").strip().lower()
        if clean and clean not in seen_emails:
            seen_emails.add(clean)
            email_recipients.append({"recipient": clean, "user": user})

    def _add_sms(phone, user):
        clean = (phone or "").strip()
        if clean and clean not in seen_sms:
            seen_sms.add(clean)
            sms_recipients.append({"recipient": clean, "user": user})

    def _add_wa(phone, user):
        clean = (phone or "").strip()
        digits = "".join(ch for ch in clean if ch.isdigit())
        if digits and digits not in seen_wa:
            seen_wa.add(digits)
            whatsapp_recipients.append({"recipient": clean, "user": user})

    for row in guardians.select_related("user"):
        if row.email_consent and row.email:
            _add_email(row.email, row.user)
        if row.sms_consent and row.phone:
            _add_sms(row.phone, row.user)
        if row.sms_consent and (row.whatsapp_phone or row.phone):
            _add_wa(row.whatsapp_phone or row.phone, row.user)

    for row in staff.select_related("user"):
        _add_email(row.email, row.user)
        _add_sms(row.phone, row.user)
        _add_wa(row.phone, row.user)

    for row in students.select_related("user"):
        _add_email(row.email, row.user)
        _add_sms(row.phone, row.user)
        _add_wa(row.phone, row.user)

    return {
        "email": email_recipients,
        "sms": sms_recipients,
        "whatsapp": whatsapp_recipients,
    }


def sms_message_text(announcement):
    return f"{announcement.title}: {announcement.body}".strip()


def estimate_announcement_dispatch(announcement, wallet=None):
    wallet = wallet or ensure_sms_wallet()
    recipients = resolve_announcement_recipients(announcement)
    sms_count = len(recipients["sms"])
    segments = sms_segment_count(sms_message_text(announcement))
    estimated_cost = (
        Decimal(sms_count) * Decimal(segments) * wallet.unit_cost_lrd
    ).quantize(Decimal("0.01"))
    return {
        "email_recipients": len(recipients["email"]),
        "sms_recipients": sms_count,
        "whatsapp_recipients": len(recipients["whatsapp"]),
        "sms_segments": segments,
        "unit_cost_lrd": float(wallet.unit_cost_lrd),
        "estimated_sms_cost_lrd": float(estimated_cost),
        "_estimated_cost_decimal": estimated_cost,
        "_recipients": recipients,
    }


def announcement_payload(announcement, *, wallet=None, include_estimate=False):
    payload = {
        "id": str(announcement.pk),
        "title": announcement.title,
        "body": announcement.body,
        "audience_type": announcement.audience_type,
        "audience_label": announcement.get_audience_type_display(),
        "target_campus_id": str(announcement.target_campus_id) if announcement.target_campus_id else None,
        "target_campus_name": announcement.target_campus.name if announcement.target_campus else None,
        "target_division_id": str(announcement.target_division_id) if announcement.target_division_id else None,
        "target_division_name": announcement.target_division.name if announcement.target_division else None,
        "target_grade_id": str(announcement.target_grade_id) if announcement.target_grade_id else None,
        "target_grade_name": announcement.target_grade.name if announcement.target_grade else None,
        "channels": list(announcement.channels or []),
        "whatsapp_template_name": announcement.whatsapp_template_name,
        "status": announcement.status,
        "scheduled_for": announcement.scheduled_for.isoformat() if announcement.scheduled_for else None,
        "published_at": announcement.published_at.isoformat() if announcement.published_at else None,
        "estimated_sms_recipients": announcement.estimated_sms_recipients,
        "estimated_sms_segments": announcement.estimated_sms_segments,
        "estimated_sms_cost_lrd": float(announcement.estimated_sms_cost_lrd),
        "actual_sms_sent": announcement.actual_sms_sent,
        "actual_sms_cost_lrd": float(announcement.actual_sms_cost_lrd),
        "created_by_name": announcement.created_by.display_name if announcement.created_by else None,
        "published_by_name": announcement.published_by.display_name if announcement.published_by else None,
        "created_at": announcement.created_at.isoformat(),
        "updated_at": announcement.updated_at.isoformat(),
    }
    if include_estimate:
        est = estimate_announcement_dispatch(announcement, wallet=wallet)
        payload["estimate"] = {
            "email_recipients": est["email_recipients"],
            "sms_recipients": est["sms_recipients"],
            "whatsapp_recipients": est["whatsapp_recipients"],
            "sms_segments": est["sms_segments"],
            "unit_cost_lrd": est["unit_cost_lrd"],
            "estimated_sms_cost_lrd": est["estimated_sms_cost_lrd"],
        }
    return payload


def student_announcements_queryset(student):
    """Return published announcements strictly matching a single student's profile."""
    classroom = student.current_classroom
    division_id = (
        classroom.grade_level.division_id
        if classroom and classroom.grade_level_id
        else None
    )
    grade_id = classroom.grade_level_id if classroom and classroom.grade_level_id else None

    audience_q = Q(
        audience_type__in={
            Announcement.AudienceType.ALL_CAMPUS,
            Announcement.AudienceType.STUDENTS_ONLY,
        }
    )
    if student.campus_id:
        audience_q |= Q(
            audience_type=Announcement.AudienceType.CAMPUS,
            target_campus_id=student.campus_id,
        )
    if division_id:
        audience_q |= Q(
            audience_type=Announcement.AudienceType.DIVISION,
            target_division_id=division_id,
        )
    if grade_id:
        audience_q |= Q(
            audience_type=Announcement.AudienceType.GRADE,
            target_grade_id=grade_id,
        )
    if student.is_waec_candidate:
        audience_q |= Q(audience_type=Announcement.AudienceType.WAEC_CANDIDATES)

    return (
        Announcement.objects.select_related(
            "target_campus",
            "target_division",
            "target_grade",
            "created_by",
            "published_by",
        )
        .filter(status=Announcement.Status.PUBLISHED)
        .filter(audience_q)
    )


def _visible_announcements_queryset(memberships, actor):
    roles = _roles(memberships)
    qs = Announcement.objects.select_related(
        "target_campus",
        "target_division",
        "target_grade",
        "created_by",
        "published_by",
    )
    if roles.intersection(ANNOUNCEMENT_WRITE_ROLES | WALLET_READ_ROLES):
        return qs
    qs = qs.filter(status=Announcement.Status.PUBLISHED)
    if PARENT in roles:
        return qs.filter(
            audience_type__in={
                Announcement.AudienceType.ALL_CAMPUS,
                Announcement.AudienceType.PARENTS_ONLY,
                Announcement.AudienceType.CAMPUS,
                Announcement.AudienceType.DIVISION,
                Announcement.AudienceType.GRADE,
                Announcement.AudienceType.WAEC_CANDIDATES,
            }
        )
    if TEACHER in roles:
        return qs.filter(
            audience_type__in={
                Announcement.AudienceType.ALL_CAMPUS,
                Announcement.AudienceType.TEACHERS_ONLY,
                Announcement.AudienceType.CAMPUS,
                Announcement.AudienceType.DIVISION,
            }
        )
    if STUDENT in roles:
        student = (
            Student.objects.select_related(
                "current_classroom",
                "current_classroom__grade_level",
            )
            .filter(user=actor)
            .first()
        )
        if student is None:
            return qs.filter(audience_type=Announcement.AudienceType.ALL_CAMPUS)
        return student_announcements_queryset(student)
    return qs.filter(audience_type=Announcement.AudienceType.ALL_CAMPUS)


def list_announcements(params, memberships, actor):
    _assert_roles(memberships, ALL_SCHOOL_ROLES)
    qs = _visible_announcements_queryset(memberships, actor)
    status = str(params.get("status") or "").strip().upper()
    if status:
        qs = qs.filter(status=status)
    audience = str(params.get("audience_type") or "").strip()
    if audience:
        qs = qs.filter(audience_type=audience)
    search = str(params.get("search") or "").strip()
    if search:
        qs = qs.filter(Q(title__icontains=search) | Q(body__icontains=search))
    return qs


def announcements_summary(memberships, actor):
    qs = _visible_announcements_queryset(memberships, actor)
    return {
        "total": qs.count(),
        "draft": qs.filter(status=Announcement.Status.DRAFT).count(),
        "scheduled": qs.filter(status=Announcement.Status.SCHEDULED).count(),
        "published": qs.filter(status=Announcement.Status.PUBLISHED).count(),
        "archived": qs.filter(status=Announcement.Status.ARCHIVED).count(),
    }


def _get_announcement_or_404(announcement_id, memberships, actor):
    uid = _parse_uuid(announcement_id, "announcement_id")
    row = _visible_announcements_queryset(memberships, actor).filter(pk=uid).first()
    if row is None:
        raise NotFound()
    return row


def get_announcement_detail(announcement_id, memberships, actor):
    row = _get_announcement_or_404(announcement_id, memberships, actor)
    include_estimate = bool(_roles(memberships).intersection(ANNOUNCEMENT_WRITE_ROLES | WALLET_READ_ROLES))
    payload = announcement_payload(row, include_estimate=include_estimate)
    if _roles(memberships).intersection(LOG_READ_ROLES):
        logs = NotificationLog.objects.filter(
            app_scope="demo",
            reference_type="announcement",
            reference_id=str(row.pk),
        )[:50]
        payload["delivery_logs"] = [notification_log_payload(item) for item in logs]
    return payload


def _validate_announcement_fields(data, *, partial=False, existing=None):
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})
    cleaned = {}
    if not partial or "title" in data:
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValidationError({"title": ["Enter a notice title."]})
        cleaned["title"] = title[:200]
    if not partial or "body" in data:
        body = str(data.get("body") or "").strip()
        if not body:
            raise ValidationError({"body": ["Enter the notice message."]})
        cleaned["body"] = body
    if not partial or "audience_type" in data:
        audience = str(
            data.get("audience_type") or Announcement.AudienceType.ALL_CAMPUS
        ).strip()
        if audience not in VALID_AUDIENCES:
            raise ValidationError({"audience_type": ["Choose a valid audience."]})
        cleaned["audience_type"] = audience
    else:
        audience = existing.audience_type

    if "target_campus_id" in data or not partial:
        raw_campus = data.get("target_campus_id")
        if audience == Announcement.AudienceType.CAMPUS:
            if not raw_campus:
                raise ValidationError({"target_campus_id": ["Select a target campus."]})
            campus = Campus.objects.filter(pk=_parse_uuid(raw_campus, "target_campus_id")).first()
            if campus is None:
                raise ValidationError({"target_campus_id": ["Campus not found."]})
            cleaned["target_campus"] = campus
        else:
            cleaned["target_campus"] = None

    if "target_division_id" in data or not partial:
        raw_div = data.get("target_division_id")
        if audience == Announcement.AudienceType.DIVISION:
            if not raw_div:
                raise ValidationError({"target_division_id": ["Select a target division."]})
            division = Division.objects.filter(pk=_parse_uuid(raw_div, "target_division_id")).first()
            if division is None:
                raise ValidationError({"target_division_id": ["Division not found."]})
            cleaned["target_division"] = division
        else:
            cleaned["target_division"] = None

    if "target_grade_id" in data or not partial:
        raw_grade = data.get("target_grade_id")
        if audience == Announcement.AudienceType.GRADE:
            if not raw_grade:
                raise ValidationError({"target_grade_id": ["Select a target grade."]})
            grade = GradeLevel.objects.filter(pk=_parse_uuid(raw_grade, "target_grade_id")).first()
            if grade is None:
                raise ValidationError({"target_grade_id": ["Grade level not found."]})
            cleaned["target_grade"] = grade
        else:
            cleaned["target_grade"] = None

    if not partial or "channels" in data:
        raw_channels = data.get("channels")
        if raw_channels is None:
            raw_channels = [Announcement.Channel.IN_APP]
        if not isinstance(raw_channels, list) or not raw_channels:
            raise ValidationError({"channels": ["Select at least one delivery channel."]})
        channels = []
        for ch in raw_channels:
            code = str(ch or "").strip().upper()
            if code not in VALID_CHANNELS:
                raise ValidationError({"channels": [f"Invalid channel: {ch}"]})
            if code not in channels:
                channels.append(code)
        cleaned["channels"] = channels

    if "whatsapp_template_name" in data:
        cleaned["whatsapp_template_name"] = str(data.get("whatsapp_template_name") or "").strip()[:120]

    if "scheduled_for" in data:
        raw_sched = data.get("scheduled_for")
        if raw_sched in (None, ""):
            cleaned["scheduled_for"] = None
            if existing and existing.status == Announcement.Status.SCHEDULED:
                cleaned["status"] = Announcement.Status.DRAFT
        else:
            dt = parse_datetime(str(raw_sched))
            if dt is None:
                raise ValidationError({"scheduled_for": ["Enter a valid date and time."]})
            if timezone.is_naive(dt):
                dt = timezone.make_aware(dt, timezone.get_current_timezone())
            if dt <= timezone.now():
                raise ValidationError({"scheduled_for": ["Scheduled time must be in the future."]})
            cleaned["scheduled_for"] = dt
            cleaned["status"] = Announcement.Status.SCHEDULED

    return cleaned


def create_announcement(data, memberships, actor):
    _assert_roles(memberships, ANNOUNCEMENT_WRITE_ROLES)
    cleaned = _validate_announcement_fields(data, partial=False)
    announcement = Announcement(**cleaned, created_by=actor)
    est = estimate_announcement_dispatch(announcement)
    announcement.estimated_sms_recipients = est["sms_recipients"]
    announcement.estimated_sms_segments = est["sms_segments"]
    announcement.estimated_sms_cost_lrd = est["_estimated_cost_decimal"]
    announcement.save()
    _audit(
        actor=actor,
        memberships=memberships,
        action="announcement_create",
        entity_type="Announcement",
        entity_id=announcement.pk,
        after_json={"title": announcement.title, "status": announcement.status},
        headline=f"Created notice '{announcement.title}'",
    )
    if announcement.status == Announcement.Status.SCHEDULED and announcement.scheduled_for:
        _enqueue_scheduled_publish(announcement)
    return announcement_payload(announcement, include_estimate=True)


def update_announcement(announcement_id, data, memberships, actor):
    _assert_roles(memberships, ANNOUNCEMENT_WRITE_ROLES)
    announcement = _get_announcement_or_404(announcement_id, memberships, actor)
    if announcement.status not in {Announcement.Status.DRAFT, Announcement.Status.SCHEDULED}:
        raise EnvelopeError(
            400,
            "announcement_locked",
            "Only draft or scheduled announcements can be edited.",
        )
    cleaned = _validate_announcement_fields(data, partial=True, existing=announcement)
    for field, value in cleaned.items():
        setattr(announcement, field, value)
    est = estimate_announcement_dispatch(announcement)
    announcement.estimated_sms_recipients = est["sms_recipients"]
    announcement.estimated_sms_segments = est["sms_segments"]
    announcement.estimated_sms_cost_lrd = est["_estimated_cost_decimal"]
    announcement.save()
    _audit(
        actor=actor,
        memberships=memberships,
        action="announcement_update",
        entity_type="Announcement",
        entity_id=announcement.pk,
        after_json={"title": announcement.title, "status": announcement.status},
        headline=f"Updated notice '{announcement.title}'",
    )
    if announcement.status == Announcement.Status.SCHEDULED and announcement.scheduled_for:
        _enqueue_scheduled_publish(announcement)
    return announcement_payload(announcement, include_estimate=True)


def delete_announcement(announcement_id, memberships, actor):
    _assert_roles(memberships, ANNOUNCEMENT_DELETE_ROLES)
    announcement = _get_announcement_or_404(announcement_id, memberships, actor)
    if announcement.status != Announcement.Status.DRAFT:
        raise EnvelopeError(
            400,
            "announcement_locked",
            "Only draft announcements can be deleted. Archive published notices instead.",
        )
    title = announcement.title
    pk = announcement.pk
    announcement.delete()
    _audit(
        actor=actor,
        memberships=memberships,
        action="announcement_delete",
        entity_type="Announcement",
        entity_id=pk,
        headline=f"Deleted draft notice '{title}'",
    )


def archive_announcement(announcement_id, memberships, actor):
    _assert_roles(memberships, ANNOUNCEMENT_WRITE_ROLES)
    announcement = _get_announcement_or_404(announcement_id, memberships, actor)
    if announcement.status == Announcement.Status.ARCHIVED:
        return announcement_payload(announcement, include_estimate=True)
    announcement.status = Announcement.Status.ARCHIVED
    announcement.save(update_fields=["status", "updated_at"])
    _audit(
        actor=actor,
        memberships=memberships,
        action="announcement_archive",
        entity_type="Announcement",
        entity_id=announcement.pk,
        headline=f"Archived notice '{announcement.title}'",
    )
    return announcement_payload(announcement, include_estimate=True)


def preflight_sms_unconfigured(announcement_id, memberships, actor):
    """Fail closed with 503 and persist UNCONFIGURED logs before any atomic block."""
    _assert_roles(memberships, ANNOUNCEMENT_WRITE_ROLES)
    uid = _parse_uuid(announcement_id, "announcement_id")
    precheck = Announcement.objects.filter(pk=uid).first()
    if precheck is None:
        raise NotFound()
    if precheck.status not in {Announcement.Status.DRAFT, Announcement.Status.SCHEDULED}:
        raise EnvelopeError(
            400,
            "announcement_already_published",
            "This announcement cannot be published from its current status.",
        )
    pre_channels = list(precheck.channels or [])
    if Announcement.Channel.SMS in pre_channels and not sms_configured():
        other_deliverable = any(
            ch == Announcement.Channel.IN_APP
            or (ch == Announcement.Channel.EMAIL and email_configured())
            or (ch == Announcement.Channel.WHATSAPP and whatsapp_configured())
            for ch in pre_channels
        )
        if not other_deliverable:
            recipients = resolve_announcement_recipients(precheck)["sms"]
            if recipients:
                for target in recipients:
                    NotificationLog.objects.create(
                        user=target["user"],
                        channel=NotificationLog.Channel.SMS,
                        status=NotificationLog.Status.UNCONFIGURED,
                        recipient=target["recipient"][:254],
                        subject=precheck.title[:200],
                        provider=sms_provider(),
                        app_scope="demo",
                        reference_type="announcement",
                        reference_id=str(precheck.pk),
                    )
            else:
                NotificationLog.objects.create(
                    user=actor,
                    channel=NotificationLog.Channel.SMS,
                    status=NotificationLog.Status.UNCONFIGURED,
                    recipient="",
                    subject=precheck.title[:200],
                    provider=sms_provider(),
                    app_scope="demo",
                    reference_type="announcement",
                    reference_id=str(precheck.pk),
                )
            raise EnvelopeError(
                503,
                "sms_unconfigured",
                "SMS gateway is not configured. Configure SMS credentials before sending SMS-only notices.",
            )


def publish_announcement(announcement_id, memberships, actor):
    _assert_roles(memberships, ANNOUNCEMENT_WRITE_ROLES)
    ensure_sms_wallet()
    uid = _parse_uuid(announcement_id, "announcement_id")

    with transaction.atomic():
        announcement = (
            Announcement.objects.select_for_update()
            .filter(pk=uid)
            .first()
        )
        if announcement is None:
            raise NotFound()
        if announcement.status not in {Announcement.Status.DRAFT, Announcement.Status.SCHEDULED}:
            raise EnvelopeError(
                400,
                "announcement_already_published",
                "This announcement cannot be published from its current status.",
            )

        wallet = SmsWallet.objects.select_for_update().get(singleton=True)
        est = estimate_announcement_dispatch(announcement, wallet=wallet)
        channels = list(announcement.channels or [])
        sms_requested = Announcement.Channel.SMS in channels
        reserved_amount = Decimal("0.00")

        if sms_requested and sms_configured():
            needed = est["_estimated_cost_decimal"]
            if (
                needed > Decimal("0.00")
                and wallet.balance_lrd < needed
                and not wallet.allow_platform_credit_override
            ):
                raise EnvelopeError(
                    400,
                    "insufficient_sms_balance",
                    f"Insufficient SMS Wallet balance. Need LRD {needed:,.2f}, available LRD {wallet.balance_lrd:,.2f}.",
                )
            if needed > Decimal("0.00"):
                wallet.balance_lrd = (wallet.balance_lrd - needed).quantize(Decimal("0.01"))
                wallet.sender_id = sms_sender_id()
                wallet.save(update_fields=["balance_lrd", "sender_id", "updated_at"])
                reserved_amount = needed
                SmsWalletTransaction.objects.create(
                    wallet=wallet,
                    transaction_type=SmsWalletTransaction.TransactionType.DISPATCH_DEBIT,
                    amount_lrd=needed,
                    balance_after_lrd=wallet.balance_lrd,
                    payment_method=SmsWalletTransaction.PaymentMethod.SYSTEM,
                    reference=f"ANN-{str(announcement.pk)[:8].upper()}",
                    note=f"Reserved for {est['sms_recipients']} SMS recipients ({est['sms_segments']} seg)",
                    announcement=announcement,
                    created_by=actor,
                )

        announcement.status = Announcement.Status.PUBLISHED
        announcement.published_at = timezone.now()
        announcement.published_by = actor
        announcement.estimated_sms_recipients = est["sms_recipients"]
        announcement.estimated_sms_segments = est["sms_segments"]
        announcement.estimated_sms_cost_lrd = est["_estimated_cost_decimal"]
        announcement.save(
            update_fields=[
                "status",
                "published_at",
                "published_by",
                "estimated_sms_recipients",
                "estimated_sms_segments",
                "estimated_sms_cost_lrd",
                "updated_at",
            ]
        )
        _audit(
            actor=actor,
            memberships=memberships,
            action="announcement_publish",
            entity_type="Announcement",
            entity_id=announcement.pk,
            after_json={
                "channels": channels,
                "reserved_sms_lrd": float(reserved_amount),
                "sms_recipients": est["sms_recipients"],
            },
            headline=f"Published notice '{announcement.title}'",
        )

        from demo.tasks import dispatch_announcement_notifications

        transaction.on_commit(
            lambda: dispatch_announcement_notifications.delay(
                str(announcement.pk),
                str(reserved_amount),
                int(est["sms_segments"]),
            )
        )

    return announcement_payload(announcement, include_estimate=True)


def _enqueue_scheduled_publish(announcement):
    try:
        from demo.tasks import publish_scheduled_announcement

        publish_scheduled_announcement.apply_async(
            args=[str(announcement.pk), announcement.updated_at.isoformat()],
            eta=announcement.scheduled_for,
        )
    except Exception:
        # Safety-net due sweep will still pick up the scheduled announcement.
        pass


def notification_log_payload(log):
    return {
        "id": str(log.pk),
        "channel": log.channel,
        "status": log.status,
        "recipient": log.recipient,
        "subject": log.subject,
        "provider": log.provider,
        "provider_message_id": log.provider_message_id,
        "error_message": log.error_message,
        "reference_type": log.reference_type,
        "reference_id": log.reference_id,
        "created_at": log.created_at.isoformat(),
    }


def list_notification_logs(params, memberships):
    _assert_roles(memberships, LOG_READ_ROLES)
    qs = NotificationLog.objects.filter(app_scope="demo")
    channel = str(params.get("channel") or "").strip().lower()
    if channel:
        qs = qs.filter(channel=channel)
    status = str(params.get("status") or "").strip().upper()
    if status:
        qs = qs.filter(status=status)
    announcement_id = str(params.get("announcement_id") or "").strip()
    if announcement_id:
        qs = qs.filter(reference_type="announcement", reference_id=announcement_id)
    search = str(params.get("search") or "").strip()
    if search:
        qs = qs.filter(Q(recipient__icontains=search) | Q(subject__icontains=search))
    return qs


def _inquiries_queryset(memberships, actor):
    roles = _roles(memberships)
    qs = ParentInquiry.objects.select_related(
        "guardian",
        "student",
        "assigned_to",
        "replied_by",
    ).prefetch_related("replies__author")
    if roles.intersection(INQUIRY_ALL_STAFF_ROLES):
        return qs
    if BUSINESS_MANAGER in roles:
        return qs.filter(
            Q(category=ParentInquiry.Category.FEES_CLEARANCE) | Q(assigned_to=actor)
        )
    if TEACHER in roles:
        return qs.filter(
            Q(assigned_to=actor) | Q(student__current_classroom__homeroom_teacher=actor)
        ).distinct()
    if PARENT in roles:
        return qs.filter(guardian__user=actor)
    raise PermissionDenied()


def _normalize_inquiry_category(raw):
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    aliases = {
        "academic": ParentInquiry.Category.ACADEMIC,
        "academics": ParentInquiry.Category.ACADEMIC,
        "fees & clearance": ParentInquiry.Category.FEES_CLEARANCE,
        "fees_clearance": ParentInquiry.Category.FEES_CLEARANCE,
        "fees": ParentInquiry.Category.FEES_CLEARANCE,
        "billing": ParentInquiry.Category.FEES_CLEARANCE,
        "welfare": ParentInquiry.Category.WELFARE,
        "transport": ParentInquiry.Category.TRANSPORT,
        "general": ParentInquiry.Category.GENERAL,
    }
    return aliases.get(text, text)


def _normalize_inquiry_status(raw):
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    aliases = {
        "open": ParentInquiry.Status.OPEN,
        "in review": ParentInquiry.Status.IN_REVIEW,
        "in_review": ParentInquiry.Status.IN_REVIEW,
        "in progress": ParentInquiry.Status.IN_REVIEW,
        "in_progress": ParentInquiry.Status.IN_REVIEW,
        "resolved": ParentInquiry.Status.RESOLVED,
        "closed": ParentInquiry.Status.RESOLVED,
    }
    return aliases.get(text, text)


def _resolve_inquiry_for_actor(inquiry_id, memberships, actor):
    uid = _parse_uuid(inquiry_id, "inquiry_id")
    inquiry = _inquiries_queryset(memberships, actor).filter(pk=uid).first()
    if inquiry is not None:
        return inquiry
    existing = ParentInquiry.objects.filter(pk=uid).first()
    if existing is not None:
        if PARENT in _roles(memberships):
            write_audit_event(
                actor=actor,
                role=_primary_role(memberships),
                app_scope="demo",
                module="portal",
                entity_type="parent_inquiry",
                entity_id=str(existing.pk),
                action="portal_access_denied",
                headline="Denied cross-parent access to parent inquiry",
            )
            raise PermissionDenied("You do not have access to this inquiry.")
        raise PermissionDenied("You do not have access to this inquiry.")
    raise NotFound()


def inquiry_reply_payload(reply):
    return {
        "id": str(reply.pk),
        "author_name": reply.author.display_name if reply.author else "School Staff",
        "author_role": reply.author_role,
        "body": reply.body,
        "created_at": reply.created_at.isoformat(),
    }


def inquiry_payload(inquiry, *, include_replies=False):
    payload = {
        "id": str(inquiry.pk),
        "guardian_id": str(inquiry.guardian_id),
        "guardian_name": inquiry.guardian.full_name,
        "guardian_phone": inquiry.guardian.phone,
        "guardian_email": inquiry.guardian.email,
        "student_id": str(inquiry.student_id) if inquiry.student_id else None,
        "student_name": inquiry.student.full_name if inquiry.student else None,
        "category": inquiry.category,
        "category_label": inquiry.get_category_display(),
        "subject": inquiry.subject,
        "body": inquiry.body,
        "status": inquiry.status,
        "status_label": inquiry.get_status_display(),
        "staff_reply": inquiry.staff_reply,
        "replied_by_id": str(inquiry.replied_by_id) if inquiry.replied_by_id else None,
        "replied_by_name": inquiry.replied_by.display_name if inquiry.replied_by else None,
        "is_unread_by_staff": bool(inquiry.is_unread_by_staff),
        "assigned_to_id": str(inquiry.assigned_to_id) if inquiry.assigned_to_id else None,
        "assigned_to_name": inquiry.assigned_to.display_name if inquiry.assigned_to else None,
        "reply_count": inquiry.replies.count(),
        "created_at": inquiry.created_at.isoformat(),
        "updated_at": inquiry.updated_at.isoformat(),
    }
    if include_replies:
        payload["replies"] = [inquiry_reply_payload(row) for row in inquiry.replies.all()]
    return payload


def list_inquiries(params, memberships, actor):
    qs = _inquiries_queryset(memberships, actor)
    status = _normalize_inquiry_status(params.get("status"))
    if status:
        qs = qs.filter(status=status)
    category = _normalize_inquiry_category(params.get("category"))
    if category:
        qs = qs.filter(category=category)
    search = str(params.get("search") or "").strip()
    if search:
        qs = qs.filter(
            Q(subject__icontains=search)
            | Q(body__icontains=search)
            | Q(guardian__full_name__icontains=search)
        )
    unread_count = _inquiries_queryset(memberships, actor).filter(is_unread_by_staff=True).count()
    return qs, unread_count


def get_inquiry_detail(inquiry_id, memberships, actor):
    inquiry = _resolve_inquiry_for_actor(inquiry_id, memberships, actor)
    if _roles(memberships).intersection(INQUIRY_STAFF_ROLES) and inquiry.is_unread_by_staff:
        inquiry.is_unread_by_staff = False
        inquiry.save(update_fields=["is_unread_by_staff", "updated_at"])
    return inquiry_payload(inquiry, include_replies=True)


def create_inquiry(data, memberships, actor):
    if PARENT not in _roles(memberships):
        raise PermissionDenied()
    guardian = GuardianProfile.objects.filter(user=actor).first()
    if guardian is None:
        raise EnvelopeError(400, "guardian_missing", "Guardian profile not found for this account.")
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})
    subject = str(data.get("subject") or "").strip()
    if not subject:
        raise ValidationError({"subject": ["Enter an inquiry subject."]})
    body = str(data.get("body") or data.get("message") or "").strip()
    if not body:
        raise ValidationError({"body": ["Enter your inquiry message."]})
    category = _normalize_inquiry_category(data.get("category") or ParentInquiry.Category.GENERAL)
    if category not in VALID_INQUIRY_CATEGORIES:
        raise ValidationError({"category": ["Choose a valid inquiry category."]})
    student = None
    raw_student = data.get("student_id")
    if raw_student:
        student_uid = _parse_uuid(raw_student, "student_id")
        link = StudentGuardianLink.objects.filter(
            guardian=guardian,
            student_id=student_uid,
        ).select_related("student").first()
        if link is None:
            raise ValidationError({"student_id": ["Selected student is not linked to your account."]})
        student = link.student

    inquiry = ParentInquiry.objects.create(
        guardian=guardian,
        student=student,
        category=category,
        subject=subject[:200],
        body=body,
        is_unread_by_staff=True,
    )
    return inquiry_payload(inquiry, include_replies=True)


def _send_inquiry_reply_email(inquiry, body):
    if inquiry.guardian.email and inquiry.guardian.email_consent and email_configured():
        from core.integrations.email_adapter import send_email

        send_email(
            recipient=inquiry.guardian.email,
            subject=f"Re: {inquiry.subject}",
            body=(
                f"Dear {inquiry.guardian.full_name},\n\n"
                f"Gojo Institute staff replied to your inquiry:\n\n"
                f"{body}\n"
            ),
            user=inquiry.guardian.user,
            app_scope="demo",
            reference_type="inquiry",
            reference_id=str(inquiry.pk),
        )


def update_inquiry(inquiry_id, data, memberships, actor):
    _assert_roles(memberships, INQUIRY_STAFF_ROLES)
    inquiry = _resolve_inquiry_for_actor(inquiry_id, memberships, actor)
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})
    updated = []
    if "status" in data:
        status = _normalize_inquiry_status(data.get("status"))
        if status not in VALID_INQUIRY_STATUSES:
            raise ValidationError({"status": ["Choose a valid inquiry status."]})
        inquiry.status = status
        updated.append("status")
    if "is_unread_by_staff" in data:
        inquiry.is_unread_by_staff = bool(data.get("is_unread_by_staff"))
        updated.append("is_unread_by_staff")
    raw_staff_reply = data.get("staff_reply")
    if raw_staff_reply is not None:
        reply_text = str(raw_staff_reply).strip()
        if reply_text:
            ParentInquiryReply.objects.create(
                inquiry=inquiry,
                author=actor,
                author_role=_primary_role(memberships),
                body=reply_text,
            )
            inquiry.staff_reply = reply_text
            inquiry.replied_by = actor
            inquiry.is_unread_by_staff = False
            if "staff_reply" not in updated:
                updated.append("staff_reply")
            if "replied_by" not in updated:
                updated.append("replied_by")
            if "is_unread_by_staff" not in updated:
                updated.append("is_unread_by_staff")
            if "status" not in data and inquiry.status == ParentInquiry.Status.OPEN:
                inquiry.status = ParentInquiry.Status.IN_REVIEW
                updated.append("status")
            _send_inquiry_reply_email(inquiry, reply_text)
    if updated:
        inquiry.save(update_fields=[*updated, "updated_at"])
    inquiry.refresh_from_db()
    return inquiry_payload(inquiry, include_replies=True)


def add_inquiry_reply(inquiry_id, data, memberships, actor):
    inquiry = _resolve_inquiry_for_actor(inquiry_id, memberships, actor)
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})
    body = str(data.get("body") or "").strip()
    if not body:
        raise ValidationError({"body": ["Enter a reply message."]})

    role = _primary_role(memberships)
    is_staff = bool(_roles(memberships).intersection(INQUIRY_STAFF_ROLES))
    ParentInquiryReply.objects.create(
        inquiry=inquiry,
        author=actor,
        author_role=role,
        body=body,
    )
    if is_staff:
        inquiry.is_unread_by_staff = False
        inquiry.staff_reply = body
        inquiry.replied_by = actor
        if inquiry.status == ParentInquiry.Status.OPEN:
            inquiry.status = ParentInquiry.Status.IN_REVIEW
        inquiry.save(
            update_fields=[
                "is_unread_by_staff",
                "staff_reply",
                "replied_by",
                "status",
                "updated_at",
            ]
        )
        _send_inquiry_reply_email(inquiry, body)
    else:
        inquiry.is_unread_by_staff = True
        if inquiry.status == ParentInquiry.Status.RESOLVED:
            inquiry.status = ParentInquiry.Status.OPEN
        inquiry.save(update_fields=["is_unread_by_staff", "status", "updated_at"])

    inquiry.refresh_from_db()
    return inquiry_payload(inquiry, include_replies=True)
