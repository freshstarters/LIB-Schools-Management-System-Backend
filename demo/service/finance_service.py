"""Business Manager finance engine: fee schedules, invoices, LRD/USD receipts, voids, and exam clearance."""

from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction
from django.db.models import F, Q, Sum
from django.db.models.functions import Coalesce
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from weasyprint import HTML

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
)
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    Campus,
    Division,
    ExamClearance,
    FeeSchedule,
    MarkingPeriod,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
)
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.finance_read import ACTIVE_INVOICE, effective_clearance_status

FINANCE_WRITE_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})
FINANCE_READ_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER, REGISTRAR, PARENT})
STAFF_FINANCE_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER, REGISTRAR})

FEE_LINE_FIELDS = (
    "tuition_lrd",
    "registration_id_lrd",
    "uniform_books_lrd",
    "waec_exam_lrd",
    "pta_activity_lrd",
    "lab_ict_lrd",
    "medical_lrd",
)

METHOD_LABELS = {
    PaymentReceipt.Method.CASH: "Campus Cash Desk",
    PaymentReceipt.Method.BANK_DEPOSIT: "Bank Deposit Slip",
    PaymentReceipt.Method.LONESTAR_MTN_MOMO: "Lonestar Cell MTN MoMo",
    PaymentReceipt.Method.ORANGE_MONEY: "Orange Money Liberia",
}


def _roles(memberships):
    return {row.role for row in memberships}


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _parse_decimal(raw, field, *, default=None, allow_zero=True):
    if raw is None or raw == "":
        if default is not None:
            return default
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")
    try:
        value = Decimal(str(raw)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        _invalid(field, "Enter a valid amount.")
    if allow_zero:
        if value < Decimal("0.00"):
            _invalid(field, "Amount cannot be negative.")
    elif value <= Decimal("0.00"):
        _invalid(field, "Amount must be greater than zero.")
    return value


def _parse_bool(value, *, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def _actor_name(actor):
    if actor is None:
        return "System"
    return (getattr(actor, "display_name", None) or getattr(actor, "email", "") or "User").strip()


def _actor_role(memberships):
    roles = _roles(memberships)
    for role in (BUSINESS_MANAGER, PRINCIPAL, REGISTRAR, PARENT):
        if role in roles:
            return role
    return ""


def _assert_read(memberships):
    if not (_roles(memberships) & FINANCE_READ_ROLES):
        raise PermissionDenied("You do not have permission to view tuition and fee records.")


def _assert_write(memberships):
    if not (_roles(memberships) & FINANCE_WRITE_ROLES):
        raise PermissionDenied(
            "Only the Business Manager or Principal can modify fee schedules, payments, or clearance."
        )


def _is_full_finance_reader(memberships):
    return bool(_roles(memberships) & FINANCE_WRITE_ROLES)


def _is_registrar_only(memberships):
    roles = _roles(memberships)
    return REGISTRAR in roles and not bool(roles & (FINANCE_WRITE_ROLES | {PARENT}))


def _config():
    config = SchoolConfig.objects.select_related("academic_year", "active_marking_period").first()
    if config is None:
        raise EnvelopeError(
            503,
            "school_config_missing",
            "School settings are not configured.",
        )
    return config


def _resolve_academic_year(raw_year_id, config):
    if raw_year_id:
        year_id = _parse_uuid(raw_year_id, "academic_year_id")
        year = AcademicYear.objects.filter(pk=year_id).first()
        if year is None:
            raise NotFound("Academic year not found.")
        return year
    if config.academic_year is not None:
        return config.academic_year
    year = AcademicYear.objects.order_by("-is_current", "-label").first()
    if year is None:
        raise EnvelopeError(503, "academic_year_missing", "No academic year configured.")
    return year


def _visible_students(memberships, actor):
    roles = _roles(memberships)
    if roles & STAFF_FINANCE_ROLES:
        granted = [m for m in memberships if m.role in STAFF_FINANCE_ROLES]
        if any(m.campus_id is None for m in granted):
            return Student.objects.all()
        campus_ids = [m.campus_id for m in granted if m.campus_id is not None]
        return Student.objects.filter(campus_id__in=campus_ids)
    if PARENT in roles:
        linked = StudentGuardianLink.objects.filter(guardian__user=actor).values_list(
            "student_id", flat=True
        )
        return Student.objects.filter(pk__in=linked)
    if STUDENT in roles:
        return Student.objects.filter(user=actor)
    return Student.objects.none()


def _visible_campus_ids(memberships):
    roles = _roles(memberships)
    if roles & STAFF_FINANCE_ROLES:
        granted = [m for m in memberships if m.role in STAFF_FINANCE_ROLES]
        if any(m.campus_id is None for m in granted):
            return None
        return [m.campus_id for m in granted if m.campus_id is not None]
    return []


def _parse_other_fees(raw):
    if raw is None or raw == "":
        return []
    if not isinstance(raw, list):
        _invalid("other_fees", "Other fees must be a list of labeled amounts.")
    cleaned = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            _invalid("other_fees", f"Other fee #{idx + 1} must be an object.")
        label = str(entry.get("label") or "").strip()
        if not label:
            _invalid("other_fees", f"Enter a label for custom fee #{idx + 1}.")
        amount = _parse_decimal(entry.get("amount_lrd"), "other_fees", allow_zero=True)
        cleaned.append({"label": label[:80], "amount_lrd": str(amount)})
    return cleaned


def schedule_total_lrd(schedule):
    total = sum((getattr(schedule, field) or Decimal("0.00")) for field in FEE_LINE_FIELDS)
    for item in schedule.other_fees or []:
        try:
            total += Decimal(str(item.get("amount_lrd", "0")))
        except (InvalidOperation, ValueError):
            continue
    return total.quantize(Decimal("0.01"))


def schedule_itemized_dict(schedule):
    itemized = {
        field: str((getattr(schedule, field) or Decimal("0.00")).quantize(Decimal("0.01")))
        for field in FEE_LINE_FIELDS
    }
    if schedule.other_fees:
        itemized["other_fees"] = list(schedule.other_fees)
    return itemized, schedule_total_lrd(schedule)


def resolve_fee_schedule(academic_year, campus, division, session):
    if academic_year is None or campus is None or division is None:
        return None
    normalized = (
        FeeSchedule.Session.EVENING
        if str(session or "").strip().lower() == FeeSchedule.Session.EVENING
        else FeeSchedule.Session.MORNING
    )
    return (
        FeeSchedule.objects.filter(
            academic_year=academic_year,
            campus=campus,
            division=division,
            session=normalized,
            is_active=True,
        )
        .select_related("academic_year", "campus", "division")
        .first()
    )


def _serialize_schedule(row):
    waec = (row.waec_exam_lrd or Decimal("0.00")).quantize(Decimal("0.01"))
    pta = (row.pta_activity_lrd or Decimal("0.00")).quantize(Decimal("0.01"))
    total = schedule_total_lrd(row)
    return {
        "id": str(row.pk),
        "academic_year_id": str(row.academic_year_id),
        "academic_year_label": row.academic_year.label,
        "campus_id": str(row.campus_id),
        "campus_name": row.campus.name,
        "division_id": str(row.division_id),
        "division_name": row.division.name,
        "session": row.session,
        "session_label": row.get_session_display(),
        "tuition_lrd": float(row.tuition_lrd),
        "registration_id_lrd": float(row.registration_id_lrd),
        "uniform_books_lrd": float(row.uniform_books_lrd),
        "waec_exam_lrd": float(waec),
        "pta_activity_lrd": float(pta),
        "waec_pta_lrd": float(waec + pta),
        "lab_ict_lrd": float(row.lab_ict_lrd),
        "medical_lrd": float(row.medical_lrd),
        "other_fees": row.other_fees or [],
        "total_lrd": float(total),
        "is_active": row.is_active,
        "updated_at": row.updated_at.isoformat(),
    }


def list_schedules(params, memberships):
    _assert_read(memberships)
    config = _config()
    year = _resolve_academic_year(params.get("academic_year_id"), config)
    qs = FeeSchedule.objects.filter(academic_year=year).select_related(
        "academic_year", "campus", "division"
    )
    campus_ids = _visible_campus_ids(memberships)
    if campus_ids is not None:
        qs = qs.filter(campus_id__in=campus_ids)
    campus_id = str(params.get("campus_id") or "").strip()
    if campus_id:
        qs = qs.filter(campus_id=_parse_uuid(campus_id, "campus_id"))
    division_id = str(params.get("division_id") or "").strip()
    if division_id:
        qs = qs.filter(division_id=_parse_uuid(division_id, "division_id"))
    session = str(params.get("session") or "").strip().lower()
    if session in {FeeSchedule.Session.MORNING, FeeSchedule.Session.EVENING}:
        qs = qs.filter(session=session)
    active_only = params.get("is_active")
    if active_only is not None and active_only != "":
        qs = qs.filter(is_active=_parse_bool(active_only, default=True))

    return {
        "academic_year_id": str(year.pk),
        "academic_year_label": year.label,
        "can_write": _is_full_finance_reader(memberships),
        "results": [_serialize_schedule(row) for row in qs],
    }


def create_schedule(payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    config = _config()
    year = _resolve_academic_year(payload.get("academic_year_id"), config)
    campus_id = _parse_uuid(payload.get("campus_id"), "campus_id")
    division_id = _parse_uuid(payload.get("division_id"), "division_id")
    campus = Campus.objects.filter(pk=campus_id).first()
    if campus is None:
        raise NotFound("Campus not found.")
    division = Division.objects.filter(pk=division_id).first()
    if division is None:
        raise NotFound("Division not found.")

    session = str(payload.get("session") or FeeSchedule.Session.MORNING).strip().lower()
    if session not in {FeeSchedule.Session.MORNING, FeeSchedule.Session.EVENING}:
        _invalid("session", "Session must be morning or evening.")

    if FeeSchedule.objects.filter(
        academic_year=year, campus=campus, division=division, session=session
    ).exists():
        _invalid(
            "session",
            f"A {session.title()} fee schedule already exists for {campus.name} — {division.name}.",
        )

    values = {
        field: _parse_decimal(payload.get(field), field, default=Decimal("0.00"))
        for field in FEE_LINE_FIELDS
    }
    other_fees = _parse_other_fees(payload.get("other_fees"))
    is_active = _parse_bool(payload.get("is_active"), default=True)

    schedule = FeeSchedule.objects.create(
        academic_year=year,
        campus=campus,
        division=division,
        session=session,
        other_fees=other_fees,
        is_active=is_active,
        **values,
    )
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships),
        campus_id=campus.pk,
        app_scope="demo",
        module="finance",
        entity_type="FeeSchedule",
        entity_id=str(schedule.pk),
        action="created",
        after_json=_serialize_schedule(schedule),
        headline=f"{_actor_name(actor)} created {division.name} ({session.title()}) fee schedule for {campus.name}",
    )
    return _serialize_schedule(schedule)


def update_schedule(schedule_id, payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    schedule = (
        FeeSchedule.objects.select_related("academic_year", "campus", "division")
        .filter(pk=_parse_uuid(schedule_id, "schedule_id"))
        .first()
    )
    if schedule is None:
        raise NotFound("Fee schedule not found.")

    before = _serialize_schedule(schedule)
    for field in FEE_LINE_FIELDS:
        if field in payload:
            setattr(
                schedule,
                field,
                _parse_decimal(payload.get(field), field, default=Decimal("0.00")),
            )
    if "other_fees" in payload:
        schedule.other_fees = _parse_other_fees(payload.get("other_fees"))
    if "is_active" in payload:
        schedule.is_active = _parse_bool(payload.get("is_active"), default=True)
    schedule.save()

    after = _serialize_schedule(schedule)
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships),
        campus_id=schedule.campus_id,
        app_scope="demo",
        module="finance",
        entity_type="FeeSchedule",
        entity_id=str(schedule.pk),
        action="updated",
        before_json=before,
        after_json=after,
        headline=f"{_actor_name(actor)} updated {schedule.division.name} ({schedule.get_session_display()}) fee schedule",
    )
    return after


def delete_schedule(schedule_id, memberships, actor):
    _assert_write(memberships)
    schedule = (
        FeeSchedule.objects.select_related("campus", "division")
        .filter(pk=_parse_uuid(schedule_id, "schedule_id"))
        .first()
    )
    if schedule is None:
        raise NotFound("Fee schedule not found.")
    if schedule.invoices.exists():
        schedule.is_active = False
        schedule.save(update_fields=["is_active", "updated_at"])
        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            campus_id=schedule.campus_id,
            app_scope="demo",
            module="finance",
            entity_type="FeeSchedule",
            entity_id=str(schedule.pk),
            action="deactivated",
            headline=f"{_actor_name(actor)} deactivated {schedule.division.name} ({schedule.get_session_display()}) fee schedule",
        )
        return {"deactivated": True}

    snapshot = _serialize_schedule(schedule)
    campus_id = schedule.campus_id
    schedule.delete()
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships),
        campus_id=campus_id,
        app_scope="demo",
        module="finance",
        entity_type="FeeSchedule",
        entity_id=str(schedule_id),
        action="deleted",
        before_json=snapshot,
        headline=f"{_actor_name(actor)} deleted unused fee schedule",
    )
    return {"deleted": True}


def _recompute_invoice(invoice, *, today=None):
    today = today or timezone.localdate()
    paid = (
        PaymentReceipt.objects.filter(
            invoice=invoice,
            status=PaymentReceipt.Status.CONFIRMED,
        ).aggregate(total=Coalesce(Sum("settled_amount_lrd"), Decimal("0.00")))["total"]
        or Decimal("0.00")
    ).quantize(Decimal("0.01"))
    net_total = max(Decimal("0.00"), (invoice.total_lrd - invoice.discount_lrd).quantize(Decimal("0.01")))
    invoice.paid_lrd = paid

    if invoice.status == StudentInvoice.Status.VOID:
        invoice.balance_lrd = Decimal("0.00")
        invoice.credit_lrd = Decimal("0.00")
    elif invoice.status == StudentInvoice.Status.WAIVED:
        invoice.balance_lrd = Decimal("0.00")
        invoice.credit_lrd = max(Decimal("0.00"), paid - net_total).quantize(Decimal("0.01"))
    else:
        invoice.balance_lrd = max(Decimal("0.00"), net_total - paid).quantize(Decimal("0.01"))
        invoice.credit_lrd = max(Decimal("0.00"), paid - net_total).quantize(Decimal("0.01"))
        if invoice.balance_lrd == Decimal("0.00"):
            invoice.status = StudentInvoice.Status.PAID
        elif invoice.due_date is not None and invoice.due_date < today:
            invoice.status = StudentInvoice.Status.OVERDUE
        elif paid > Decimal("0.00"):
            invoice.status = StudentInvoice.Status.PARTIAL
        else:
            invoice.status = StudentInvoice.Status.OPEN

    invoice.save(update_fields=["paid_lrd", "balance_lrd", "credit_lrd", "status", "updated_at"])
    return invoice


def _student_payment_progress_pct(student, academic_year):
    invoices = list(
        StudentInvoice.objects.filter(
            student=student,
            academic_year=academic_year,
        ).exclude(status=StudentInvoice.Status.VOID)
    )
    if not invoices:
        return Decimal("0.00"), False
    if any(inv.status == StudentInvoice.Status.WAIVED for inv in invoices):
        return Decimal("100.00"), True
    net_total = sum(
        max(Decimal("0.00"), inv.total_lrd - inv.discount_lrd) for inv in invoices
    )
    paid_total = sum(inv.paid_lrd for inv in invoices)
    if net_total <= Decimal("0.00"):
        return Decimal("100.00"), True
    pct = min(Decimal("100.00"), ((paid_total / net_total) * Decimal("100.00")).quantize(Decimal("0.01")))
    return pct, True


def compute_auto_clearance_status(student, *, academic_year=None, marking_period=None, config=None):
    config = config or SchoolConfig.objects.select_related("academic_year", "active_marking_period").first()
    if marking_period is None and config is not None:
        marking_period = config.active_marking_period
    year = academic_year or (marking_period.academic_year if marking_period is not None else None)
    if year is None and config is not None:
        year = config.academic_year
    if year is None:
        return ExamClearance.Status.HOLD

    pct, has_invoice = _student_payment_progress_pct(student, year)
    if not has_invoice:
        return ExamClearance.Status.HOLD

    sem1_req = config.sem1_clearance_threshold_pct if config is not None else Decimal("50.00")
    sem2_req = config.sem2_clearance_threshold_pct if config is not None else Decimal("100.00")
    cond_req = config.conditional_clearance_threshold_pct if config is not None else Decimal("25.00")

    semester = marking_period.semester if marking_period is not None else 1
    required = sem2_req if semester >= 2 else sem1_req

    if pct >= required:
        return ExamClearance.Status.CLEARED
    if cond_req > Decimal("0.00") and pct >= cond_req:
        return ExamClearance.Status.CONDITIONAL
    return ExamClearance.Status.HOLD


def recalculate_exam_clearance(student, *, academic_year=None, marking_period=None, config=None):
    config = config or SchoolConfig.objects.select_related("academic_year", "active_marking_period").first()
    if marking_period is None and config is not None:
        marking_period = config.active_marking_period
    year = academic_year or (marking_period.academic_year if marking_period is not None else None)
    if year is None and config is not None:
        year = config.academic_year
    if marking_period is None and year is not None:
        marking_period = MarkingPeriod.objects.filter(academic_year=year).order_by("semester", "code").first()
    if marking_period is None:
        return None

    clearance, _ = ExamClearance.objects.get_or_create(
        student=student,
        marking_period=marking_period,
        defaults={"status": ExamClearance.Status.HOLD},
    )
    now = timezone.now()
    if clearance.is_manual_override and (clearance.expires_at is None or clearance.expires_at > now):
        return clearance

    if clearance.is_manual_override and clearance.expires_at is not None and clearance.expires_at <= now:
        clearance.is_manual_override = False
        clearance.override_reason = ""
        clearance.override_by = None
        clearance.expires_at = None

    clearance.status = compute_auto_clearance_status(
        student,
        academic_year=year,
        marking_period=marking_period,
        config=config,
    )
    clearance.save(
        update_fields=[
            "status",
            "is_manual_override",
            "override_reason",
            "override_by",
            "expires_at",
            "updated_at",
        ]
    )
    return clearance


def recalculate_all_exam_clearances(*, config=None):
    config = config or SchoolConfig.objects.select_related("academic_year", "active_marking_period").first()
    if config is None or config.active_marking_period is None:
        return 0
    period = config.active_marking_period
    year = period.academic_year
    updated = 0
    for student in Student.objects.filter(status__in=ROSTER_STATUSES).iterator():
        recalculate_exam_clearance(
            student,
            academic_year=year,
            marking_period=period,
            config=config,
        )
        updated += 1
    return updated


def _sync_waec_fee_status(student, academic_year):
    from demo.models import WaecCandidate
    from demo.service.waec_service import apply_readiness

    candidate = WaecCandidate.objects.filter(student=student, academic_year=academic_year).first()
    if candidate is None:
        return
    invoices = list(
        StudentInvoice.objects.filter(student=student, academic_year=academic_year).exclude(
            status=StudentInvoice.Status.VOID
        )
    )
    if not invoices:
        fee_status = WaecCandidate.FeeStatus.UNPAID
    elif all(
        inv.status in {StudentInvoice.Status.PAID, StudentInvoice.Status.WAIVED}
        for inv in invoices
    ):
        fee_status = WaecCandidate.FeeStatus.PAID
    elif any(
        inv.status in {StudentInvoice.Status.PARTIAL, StudentInvoice.Status.PAID, StudentInvoice.Status.WAIVED}
        or inv.paid_lrd > Decimal("0.00")
        for inv in invoices
    ):
        fee_status = WaecCandidate.FeeStatus.PARTIAL
    else:
        fee_status = WaecCandidate.FeeStatus.UNPAID

    candidate.exam_fee_status = fee_status
    apply_readiness(candidate)
    candidate.save(update_fields=["exam_fee_status", "readiness_status", "updated_at"])


def _allocate_invoice_number(academic_year):
    prefix = f"INV-{academic_year.label.replace('/', '')}-"
    existing = (
        StudentInvoice.objects.filter(invoice_number__startswith=prefix)
        .order_by("-invoice_number")
        .values_list("invoice_number", flat=True)
        .first()
    )
    seq = 1
    if existing:
        try:
            seq = int(existing.rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = StudentInvoice.objects.count() + 1
    while StudentInvoice.objects.filter(invoice_number=f"{prefix}{seq:05d}").exists():
        seq += 1
    return f"{prefix}{seq:05d}"


def _allocate_receipt_number(paid_at):
    prefix = f"RCP-{paid_at.year}-"
    existing = (
        PaymentReceipt.objects.filter(receipt_number__startswith=prefix)
        .order_by("-receipt_number")
        .values_list("receipt_number", flat=True)
        .first()
    )
    seq = 901
    if existing:
        try:
            seq = max(901, int(existing.rsplit("-", 1)[-1]) + 1)
        except ValueError:
            seq = 901 + PaymentReceipt.objects.count()
    while PaymentReceipt.objects.filter(receipt_number=f"{prefix}{seq:05d}").exists():
        seq += 1
    return f"{prefix}{seq:05d}"


def _serialize_receipt(receipt, *, mask_amounts=False):
    invoice = receipt.invoice
    student = invoice.student
    return {
        "id": str(receipt.pk),
        "receipt_number": receipt.receipt_number,
        "invoice_id": str(invoice.pk),
        "invoice_number": invoice.invoice_number,
        "student_id": str(student.pk),
        "student_code": student.student_code,
        "student_name": student.full_name,
        "campus_name": student.campus.name if student.campus_id else "",
        "method": receipt.method,
        "method_label": METHOD_LABELS.get(receipt.method, receipt.get_method_display()),
        "bank_name": receipt.bank_name,
        "reference_number": receipt.reference_number,
        "tendered_currency": receipt.tendered_currency,
        "tendered_amount": None if mask_amounts else float(receipt.tendered_amount),
        "fx_rate_lrd_per_usd": float(receipt.fx_rate_lrd_per_usd),
        "settled_amount_lrd": None if mask_amounts else float(receipt.settled_amount_lrd),
        "status": receipt.status,
        "status_label": receipt.get_status_display(),
        "notes": receipt.notes,
        "recorded_by_name": _actor_name(receipt.recorded_by) if receipt.recorded_by_id else "",
        "void_reason": receipt.void_reason,
        "voided_by_name": _actor_name(receipt.voided_by) if receipt.voided_by_id else "",
        "voided_at": receipt.voided_at.isoformat() if receipt.voided_at else None,
        "paid_at": receipt.paid_at.isoformat(),
        "created_at": receipt.created_at.isoformat(),
    }


def _clearance_payload(student, period_id=None):
    query = ExamClearance.objects.filter(student=student).select_related(
        "marking_period", "override_by", "student"
    )
    if period_id:
        row = query.filter(marking_period_id=period_id).first()
    else:
        row = query.order_by("-updated_at").first()
    if row is None:
        return {
            "status": ExamClearance.Status.HOLD,
            "status_label": "Hold",
            "is_manual_override": False,
            "override_reason": "",
            "override_by_name": "",
            "expires_at": None,
            "marking_period_id": str(period_id) if period_id else None,
            "marking_period_code": None,
        }
    status = effective_clearance_status(row)
    labels = {
        ExamClearance.Status.CLEARED: "Cleared",
        ExamClearance.Status.CONDITIONAL: "Conditional",
        ExamClearance.Status.HOLD: "Hold",
    }
    is_active_override = row.is_manual_override and (
        row.expires_at is None or row.expires_at > timezone.now()
    )
    return {
        "status": status,
        "status_label": labels.get(status, status),
        "is_manual_override": is_active_override,
        "override_reason": row.override_reason if is_active_override else "",
        "override_by_name": _actor_name(row.override_by) if is_active_override and row.override_by_id else "",
        "expires_at": row.expires_at.isoformat() if is_active_override and row.expires_at else None,
        "marking_period_id": str(row.marking_period_id),
        "marking_period_code": row.marking_period.code,
    }


def _serialize_invoice(invoice, *, active_period_id=None, mask_amounts=False, include_receipts=False):
    student = invoice.student
    classroom = student.current_classroom
    net_total = max(Decimal("0.00"), invoice.total_lrd - invoice.discount_lrd)
    if invoice.status == StudentInvoice.Status.WAIVED:
        pct = 100
    elif net_total <= Decimal("0.00"):
        pct = 100
    else:
        pct = min(100, int(((invoice.paid_lrd / net_total) * 100).quantize(Decimal("1"))))
    clearance = _clearance_payload(student, period_id=active_period_id)
    session = invoice.session or (classroom.session if classroom is not None else "")
    payload = {
        "id": str(invoice.pk),
        "invoice_number": invoice.invoice_number,
        "student_id": str(student.pk),
        "student_code": student.student_code,
        "student_name": student.full_name,
        "campus_id": str(student.campus_id),
        "campus_name": student.campus.name if student.campus_id else "",
        "classroom_id": str(classroom.pk) if classroom is not None else None,
        "classroom_name": classroom.display_name if classroom is not None else None,
        "grade_name": classroom.grade_level.name if classroom is not None else None,
        "division_name": classroom.grade_level.division.name if classroom is not None else None,
        "session": session,
        "session_label": "Evening" if session == "evening" else ("Morning" if session == "morning" else ""),
        "academic_year_id": str(invoice.academic_year_id),
        "academic_year_label": invoice.academic_year.label,
        "fee_schedule_id": str(invoice.fee_schedule_id) if invoice.fee_schedule_id else None,
        "itemized": {} if mask_amounts else (invoice.itemized or {}),
        "total_lrd": None if mask_amounts else float(invoice.total_lrd),
        "discount_lrd": None if mask_amounts else float(invoice.discount_lrd),
        "discount_reason": "" if mask_amounts else invoice.discount_reason,
        "net_total_lrd": None if mask_amounts else float(net_total),
        "paid_lrd": None if mask_amounts else float(invoice.paid_lrd),
        "balance_lrd": None if mask_amounts else float(invoice.balance_lrd),
        "credit_lrd": None if mask_amounts else float(invoice.credit_lrd),
        "payment_progress_pct": pct,
        "status": invoice.status,
        "status_label": invoice.get_status_display(),
        "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        "fx_rate_snapshot": float(invoice.fx_rate_snapshot) if invoice.fx_rate_snapshot else None,
        "exam_clearance": clearance["status"],
        "exam_clearance_detail": clearance,
        "created_at": invoice.created_at.isoformat(),
        "updated_at": invoice.updated_at.isoformat(),
    }
    if include_receipts:
        if mask_amounts:
            payload["receipts"] = []
        else:
            receipts = invoice.receipts.select_related("recorded_by", "voided_by").order_by("-paid_at", "-created_at")
            payload["receipts"] = [_serialize_receipt(r) for r in receipts]
    return payload


def list_invoices(params, memberships, actor):
    _assert_read(memberships)
    config = _config()
    year = _resolve_academic_year(params.get("academic_year_id"), config)
    mask_amounts = _is_registrar_only(memberships)
    can_write = _is_full_finance_reader(memberships)

    visible_students = _visible_students(memberships, actor)
    base_qs = (
        StudentInvoice.objects.filter(
            academic_year=year,
            student__in=visible_students,
        )
        .select_related(
            "student",
            "student__campus",
            "student__current_classroom",
            "student__current_classroom__grade_level",
            "student__current_classroom__grade_level__division",
            "academic_year",
        )
        .order_by("-created_at")
    )

    today = timezone.localdate()
    StudentInvoice.objects.filter(
        academic_year=year,
        student__in=visible_students,
        status__in=[StudentInvoice.Status.OPEN, StudentInvoice.Status.PARTIAL],
        due_date__lt=today,
        balance_lrd__gt=Decimal("0.00"),
    ).update(status=StudentInvoice.Status.OVERDUE)

    active_qs = base_qs.exclude(status=StudentInvoice.Status.VOID)
    if mask_amounts:
        summary = {
            "financial_masked": True,
            "total_billed_lrd": None,
            "total_collected_lrd": None,
            "total_outstanding_lrd": None,
            "cleared_count": 0,
            "total_students_count": active_qs.values("student_id").distinct().count(),
        }
    else:
        agg = active_qs.aggregate(
            total_billed=Coalesce(Sum("total_lrd"), Decimal("0.00")),
            total_discount=Coalesce(Sum("discount_lrd"), Decimal("0.00")),
            total_paid=Coalesce(Sum("paid_lrd"), Decimal("0.00")),
            total_balance=Coalesce(Sum("balance_lrd"), Decimal("0.00")),
        )
        billed = max(Decimal("0.00"), (agg["total_billed"] or Decimal("0.00")) - (agg["total_discount"] or Decimal("0.00")))
        summary = {
            "financial_masked": False,
            "total_billed_lrd": float(billed),
            "total_collected_lrd": float(agg["total_paid"] or Decimal("0.00")),
            "total_outstanding_lrd": float(agg["total_balance"] or Decimal("0.00")),
            "cleared_count": (
                ExamClearance.objects.filter(
                    student__in=visible_students,
                    marking_period=config.active_marking_period,
                    status=ExamClearance.Status.CLEARED,
                )
                .values("student_id")
                .distinct()
                .count()
                if config.active_marking_period_id
                else 0
            ),
            "total_students_count": active_qs.values("student_id").distinct().count(),
        }

    filtered = base_qs
    student_id = str(params.get("student_id") or "").strip()
    if student_id:
        filtered = filtered.filter(student_id=_parse_uuid(student_id, "student_id"))
    campus_id = str(params.get("campus_id") or "").strip()
    if campus_id:
        filtered = filtered.filter(student__campus_id=_parse_uuid(campus_id, "campus_id"))
    session = str(params.get("session") or "").strip().lower()
    if session in {"morning", "evening"}:
        filtered = filtered.filter(
            Q(session=session) | Q(session="", student__current_classroom__session=session)
        )
    status = str(params.get("status") or "").strip().lower()
    if status in set(StudentInvoice.Status.values):
        filtered = filtered.filter(status=status)
    clearance_filter = str(params.get("clearance") or "").strip().lower()
    if clearance_filter in set(ExamClearance.Status.values) and config.active_marking_period_id:
        matching_students = ExamClearance.objects.filter(
            marking_period=config.active_marking_period,
            status=clearance_filter,
        ).values_list("student_id", flat=True)
        filtered = filtered.filter(student_id__in=matching_students)

    q = str(params.get("q") or params.get("search") or "").strip()
    if q:
        filtered = filtered.filter(
            Q(invoice_number__icontains=q)
            | Q(student__full_name__icontains=q)
            | Q(student__student_code__icontains=q)
        )

    rows = list(filtered[:200])
    period_id = config.active_marking_period_id
    return {
        "academic_year_id": str(year.pk),
        "academic_year_label": year.label,
        "lrd_per_usd": float(config.lrd_per_usd),
        "can_write": can_write,
        "financial_masked": mask_amounts,
        "summary": summary,
        "count": filtered.count(),
        "results": [
            _serialize_invoice(row, active_period_id=period_id, mask_amounts=mask_amounts)
            for row in rows
        ],
    }


def get_invoice(invoice_id, memberships, actor):
    _assert_read(memberships)
    config = _config()
    mask_amounts = _is_registrar_only(memberships)
    visible_students = _visible_students(memberships, actor)
    invoice = (
        StudentInvoice.objects.filter(
            pk=_parse_uuid(invoice_id, "invoice_id"),
            student__in=visible_students,
        )
        .select_related(
            "student",
            "student__campus",
            "student__current_classroom",
            "student__current_classroom__grade_level",
            "student__current_classroom__grade_level__division",
            "academic_year",
        )
        .first()
    )
    if invoice is None:
        raise NotFound("Invoice not found.")
    return _serialize_invoice(
        invoice,
        active_period_id=config.active_marking_period_id,
        mask_amounts=mask_amounts,
        include_receipts=True,
    )


def create_invoice(payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    config = _config()
    year = _resolve_academic_year(payload.get("academic_year_id"), config)
    student_id = _parse_uuid(payload.get("student_id"), "student_id")
    student = (
        _visible_students(memberships, actor)
        .select_related("campus", "current_classroom__grade_level__division")
        .filter(pk=student_id)
        .first()
    )
    if student is None:
        raise NotFound("Student not found.")

    schedule_id = payload.get("fee_schedule_id")
    schedule = None
    if schedule_id:
        schedule = FeeSchedule.objects.filter(pk=_parse_uuid(schedule_id, "fee_schedule_id")).first()
        if schedule is None:
            raise NotFound("Fee schedule not found.")
    elif student.current_classroom is not None:
        schedule = resolve_fee_schedule(
            year,
            student.campus,
            student.current_classroom.grade_level.division,
            student.current_classroom.session,
        )

    if schedule is not None and not payload.get("itemized"):
        itemized, total_lrd = schedule_itemized_dict(schedule)
    else:
        raw_items = payload.get("itemized") or {}
        if not isinstance(raw_items, dict):
            _invalid("itemized", "Itemized fees must be an object.")
        itemized = {}
        total_lrd = Decimal("0.00")
        for key, val in raw_items.items():
            if key == "other_fees":
                parsed_other = _parse_other_fees(val)
                itemized["other_fees"] = parsed_other
                for entry in parsed_other:
                    total_lrd += Decimal(entry["amount_lrd"])
            else:
                amt = _parse_decimal(val, key, allow_zero=True)
                itemized[key] = str(amt)
                total_lrd += amt
        if not itemized:
            total_lrd = _parse_decimal(payload.get("total_lrd"), "total_lrd", allow_zero=False)
            itemized = {"tuition_lrd": str(total_lrd)}

    discount_lrd = _parse_decimal(payload.get("discount_lrd"), "discount_lrd", default=Decimal("0.00"))
    discount_reason = str(payload.get("discount_reason") or "").strip()
    if discount_lrd > Decimal("0.00") and not discount_reason:
        _invalid("discount_reason", "Enter a reason for the discount or scholarship.")
    if discount_lrd > total_lrd:
        _invalid("discount_lrd", "Discount cannot exceed total invoice amount.")

    due_date = None
    if payload.get("due_date"):
        due_date = parse_date(str(payload.get("due_date")))
        if due_date is None:
            _invalid("due_date", "Enter a valid due date (YYYY-MM-DD).")

    session = (
        schedule.session
        if schedule is not None
        else (student.current_classroom.session if student.current_classroom is not None else "")
    )
    with transaction.atomic():
        invoice = StudentInvoice.objects.create(
            invoice_number=_allocate_invoice_number(year),
            student=student,
            academic_year=year,
            fee_schedule=schedule,
            session=session,
            itemized=itemized,
            total_lrd=total_lrd.quantize(Decimal("0.01")),
            discount_lrd=discount_lrd,
            discount_reason=discount_reason,
            paid_lrd=Decimal("0.00"),
            balance_lrd=max(Decimal("0.00"), total_lrd - discount_lrd),
            credit_lrd=Decimal("0.00"),
            status=StudentInvoice.Status.OPEN,
            due_date=due_date,
            fx_rate_snapshot=config.lrd_per_usd,
        )
        _recompute_invoice(invoice)
        recalculate_exam_clearance(student, academic_year=year, config=config)
        _sync_waec_fee_status(student, year)
        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            campus_id=student.campus_id,
            app_scope="demo",
            module="finance",
            entity_type="StudentInvoice",
            entity_id=str(invoice.pk),
            action="created",
            after_json={"invoice_number": invoice.invoice_number, "total_lrd": str(invoice.total_lrd)},
            headline=f"{_actor_name(actor)} created invoice {invoice.invoice_number} for {student.full_name}",
        )
    return get_invoice(invoice.pk, memberships, actor)


def update_invoice(invoice_id, payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    config = _config()
    with transaction.atomic():
        invoice = (
            StudentInvoice.objects.select_for_update()
            .select_related("student", "academic_year")
            .filter(
                pk=_parse_uuid(invoice_id, "invoice_id"),
                student__in=_visible_students(memberships, actor),
            )
            .first()
        )
        if invoice is None:
            raise NotFound("Invoice not found.")
        if invoice.status == StudentInvoice.Status.VOID:
            raise EnvelopeError(400, "invoice_voided", "Voided invoices cannot be edited.")

        before = {
            "discount_lrd": str(invoice.discount_lrd),
            "discount_reason": invoice.discount_reason,
            "status": invoice.status,
            "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        }

        requested_status = str(payload.get("status") or "").strip().lower()
        if requested_status == StudentInvoice.Status.VOID:
            if PaymentReceipt.objects.filter(
                invoice=invoice, status=PaymentReceipt.Status.CONFIRMED
            ).exists():
                raise EnvelopeError(
                    400,
                    "confirmed_receipts_exist",
                    "Void all confirmed payment receipts on this invoice before voiding the invoice.",
                )
            invoice.status = StudentInvoice.Status.VOID

        if "discount_lrd" in payload:
            discount = _parse_decimal(payload.get("discount_lrd"), "discount_lrd", default=Decimal("0.00"))
            if discount > invoice.total_lrd:
                _invalid("discount_lrd", "Discount cannot exceed invoice total.")
            invoice.discount_lrd = discount

        if "discount_reason" in payload:
            invoice.discount_reason = str(payload.get("discount_reason") or "").strip()

        if requested_status == StudentInvoice.Status.WAIVED:
            if not invoice.discount_reason:
                _invalid("discount_reason", "Enter a reason before waiving this invoice.")
            invoice.status = StudentInvoice.Status.WAIVED
        elif invoice.discount_lrd > Decimal("0.00") and not invoice.discount_reason:
            _invalid("discount_reason", "Enter a reason for the discount or scholarship.")

        if "due_date" in payload:
            raw_due = payload.get("due_date")
            if raw_due in (None, ""):
                invoice.due_date = None
            else:
                parsed = parse_date(str(raw_due))
                if parsed is None:
                    _invalid("due_date", "Enter a valid due date (YYYY-MM-DD).")
                invoice.due_date = parsed

        invoice.save()
        _recompute_invoice(invoice)
        recalculate_exam_clearance(invoice.student, academic_year=invoice.academic_year, config=config)
        _sync_waec_fee_status(invoice.student, invoice.academic_year)

        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            campus_id=invoice.student.campus_id,
            app_scope="demo",
            module="finance",
            entity_type="StudentInvoice",
            entity_id=str(invoice.pk),
            action="updated",
            before_json=before,
            after_json={
                "discount_lrd": str(invoice.discount_lrd),
                "discount_reason": invoice.discount_reason,
                "status": invoice.status,
                "balance_lrd": str(invoice.balance_lrd),
            },
            headline=f"{_actor_name(actor)} updated invoice {invoice.invoice_number}",
        )
    return get_invoice(invoice.pk, memberships, actor)


def generate_batch_invoices(payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    config = _config()
    year = _resolve_academic_year(payload.get("academic_year_id"), config)
    campus_id = str(payload.get("campus_id") or "").strip()
    session_filter = str(payload.get("session") or "").strip().lower()
    due_date = None
    if payload.get("due_date"):
        due_date = parse_date(str(payload.get("due_date")))
        if due_date is None:
            _invalid("due_date", "Enter a valid due date (YYYY-MM-DD).")

    students_qs = (
        _visible_students(memberships, actor)
        .filter(status__in=ROSTER_STATUSES, current_classroom__isnull=False)
        .select_related(
            "campus",
            "current_classroom",
            "current_classroom__grade_level",
            "current_classroom__grade_level__division",
        )
        .order_by("student_code")
    )
    if campus_id:
        students_qs = students_qs.filter(campus_id=_parse_uuid(campus_id, "campus_id"))
    if session_filter in {"morning", "evening"}:
        students_qs = students_qs.filter(current_classroom__session=session_filter)

    already_invoiced = set(
        StudentInvoice.objects.filter(academic_year=year)
        .exclude(status=StudentInvoice.Status.VOID)
        .values_list("student_id", flat=True)
    )
    schedules = {
        (row.campus_id, row.division_id, row.session): row
        for row in FeeSchedule.objects.filter(academic_year=year, is_active=True)
    }

    created_count = 0
    skipped_existing = 0
    skipped_no_schedule = 0

    with transaction.atomic():
        for student in students_qs:
            if student.pk in already_invoiced:
                skipped_existing += 1
                continue
            classroom = student.current_classroom
            division_id = classroom.grade_level.division_id
            schedule = schedules.get((student.campus_id, division_id, classroom.session))
            if schedule is None:
                skipped_no_schedule += 1
                continue
            itemized, total_lrd = schedule_itemized_dict(schedule)
            invoice = StudentInvoice.objects.create(
                invoice_number=_allocate_invoice_number(year),
                student=student,
                academic_year=year,
                fee_schedule=schedule,
                session=schedule.session,
                itemized=itemized,
                total_lrd=total_lrd,
                discount_lrd=Decimal("0.00"),
                paid_lrd=Decimal("0.00"),
                balance_lrd=total_lrd,
                credit_lrd=Decimal("0.00"),
                status=StudentInvoice.Status.OPEN,
                due_date=due_date,
                fx_rate_snapshot=config.lrd_per_usd,
            )
            _recompute_invoice(invoice)
            recalculate_exam_clearance(student, academic_year=year, config=config)
            _sync_waec_fee_status(student, year)
            created_count += 1

        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            app_scope="demo",
            module="finance",
            entity_type="StudentInvoice",
            entity_id=str(year.pk),
            action="batch_generated",
            after_json={
                "academic_year": year.label,
                "created": created_count,
                "skipped_existing": skipped_existing,
                "skipped_no_schedule": skipped_no_schedule,
            },
            headline=f"{_actor_name(actor)} batch-generated {created_count} student invoices for {year.label}",
        )

    return {
        "academic_year_id": str(year.pk),
        "academic_year_label": year.label,
        "created": created_count,
        "skipped_existing": skipped_existing,
        "skipped_no_schedule": skipped_no_schedule,
    }


def list_payments(params, memberships, actor):
    _assert_read(memberships)
    if _is_registrar_only(memberships):
        raise PermissionDenied("Payment ledger details are restricted to Finance staff and guardians.")
    config = _config()
    year = _resolve_academic_year(params.get("academic_year_id"), config)
    visible_students = _visible_students(memberships, actor)
    qs = (
        PaymentReceipt.objects.filter(
            invoice__academic_year=year,
            invoice__student__in=visible_students,
        )
        .select_related(
            "invoice",
            "invoice__student",
            "invoice__student__campus",
            "recorded_by",
            "voided_by",
        )
        .order_by("-paid_at", "-created_at")
    )
    status = str(params.get("status") or "").strip().lower()
    if status in set(PaymentReceipt.Status.values):
        qs = qs.filter(status=status)
    method = str(params.get("method") or "").strip().lower()
    if method in set(PaymentReceipt.Method.values):
        qs = qs.filter(method=method)
    currency = str(params.get("currency") or "").strip().upper()
    if currency in set(PaymentReceipt.Currency.values):
        qs = qs.filter(tendered_currency=currency)
    q = str(params.get("q") or params.get("search") or "").strip()
    if q:
        qs = qs.filter(
            Q(receipt_number__icontains=q)
            | Q(invoice__invoice_number__icontains=q)
            | Q(invoice__student__full_name__icontains=q)
            | Q(invoice__student__student_code__icontains=q)
            | Q(reference_number__icontains=q)
        )

    rows = list(qs[:200])
    return {
        "academic_year_id": str(year.pk),
        "can_write": _is_full_finance_reader(memberships),
        "count": qs.count(),
        "results": [_serialize_receipt(row) for row in rows],
    }


def record_payment(payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    config = _config()
    invoice_id = _parse_uuid(payload.get("invoice_id"), "invoice_id")
    method = str(payload.get("method") or "").strip().lower()
    if method not in set(PaymentReceipt.Method.values):
        _invalid("method", "Select Cash, Bank Deposit, Lonestar MTN MoMo, or Orange Money.")

    bank_name = str(payload.get("bank_name") or "").strip()
    reference_number = str(payload.get("reference_number") or "").strip()
    if method == PaymentReceipt.Method.BANK_DEPOSIT:
        if not bank_name:
            _invalid("bank_name", "Enter the bank name for a bank deposit slip.")
        if not reference_number:
            _invalid("reference_number", "Enter the deposit slip number.")
    elif method in {PaymentReceipt.Method.LONESTAR_MTN_MOMO, PaymentReceipt.Method.ORANGE_MONEY}:
        if not reference_number:
            _invalid("reference_number", "Enter the mobile money transaction ID.")

    currency = str(payload.get("tendered_currency") or PaymentReceipt.Currency.LRD).strip().upper()
    if currency not in set(PaymentReceipt.Currency.values):
        _invalid("tendered_currency", "Currency must be LRD or USD.")

    tendered_amount = _parse_decimal(
        payload.get("tendered_amount"), "tendered_amount", allow_zero=False
    )
    if currency == PaymentReceipt.Currency.USD:
        raw_fx = payload.get("fx_rate_lrd_per_usd")
        fx_rate = (
            _parse_decimal(raw_fx, "fx_rate_lrd_per_usd", allow_zero=False)
            if raw_fx not in (None, "")
            else config.lrd_per_usd
        )
        settled_amount_lrd = (tendered_amount * fx_rate).quantize(Decimal("0.01"))
    else:
        fx_rate = config.lrd_per_usd
        settled_amount_lrd = tendered_amount

    allow_overpayment = _parse_bool(payload.get("allow_overpayment"), default=False)
    notes = str(payload.get("notes") or "").strip()

    raw_paid_at = str(payload.get("paid_at") or "").strip()
    if raw_paid_at:
        parsed_dt = parse_datetime(raw_paid_at)
        if parsed_dt is not None:
            paid_at = timezone.make_aware(parsed_dt) if timezone.is_naive(parsed_dt) else parsed_dt
        else:
            parsed_d = parse_date(raw_paid_at)
            if parsed_d is None:
                _invalid("paid_at", "Enter a valid payment date.")
            paid_at = timezone.make_aware(datetime.combine(parsed_d, time(12, 0)))
    else:
        paid_at = timezone.now()

    with transaction.atomic():
        invoice = (
            StudentInvoice.objects.select_for_update()
            .select_related("student", "student__campus", "academic_year")
            .filter(
                pk=invoice_id,
                student__in=_visible_students(memberships, actor),
            )
            .first()
        )
        if invoice is None:
            raise NotFound("Invoice not found.")
        if invoice.status in {StudentInvoice.Status.VOID, StudentInvoice.Status.WAIVED}:
            raise EnvelopeError(
                400,
                "invoice_closed",
                f"Cannot record payment on a {invoice.get_status_display().lower()} invoice.",
            )
        if settled_amount_lrd > invoice.balance_lrd and not allow_overpayment:
            raise ValidationError(
                {
                    "tendered_amount": [
                        (
                            f"Payment (LRD {settled_amount_lrd:,.2f}) exceeds remaining balance "
                            f"(LRD {invoice.balance_lrd:,.2f}). Enable 'Record excess as credit' to proceed."
                        )
                    ]
                }
            )

        receipt = PaymentReceipt.objects.create(
            receipt_number=_allocate_receipt_number(paid_at),
            invoice=invoice,
            method=method,
            bank_name=bank_name,
            reference_number=reference_number,
            tendered_currency=currency,
            tendered_amount=tendered_amount,
            fx_rate_lrd_per_usd=fx_rate,
            settled_amount_lrd=settled_amount_lrd,
            status=PaymentReceipt.Status.CONFIRMED,
            notes=notes,
            recorded_by=actor,
            paid_at=paid_at,
        )
        _recompute_invoice(invoice)
        recalculate_exam_clearance(invoice.student, academic_year=invoice.academic_year, config=config)
        _sync_waec_fee_status(invoice.student, invoice.academic_year)

        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            campus_id=invoice.student.campus_id,
            app_scope="demo",
            module="finance",
            entity_type="PaymentReceipt",
            entity_id=str(receipt.pk),
            action="payment_recorded",
            after_json={
                "receipt_number": receipt.receipt_number,
                "invoice_number": invoice.invoice_number,
                "tendered_currency": receipt.tendered_currency,
                "tendered_amount": str(receipt.tendered_amount),
                "fx_rate_lrd_per_usd": str(receipt.fx_rate_lrd_per_usd),
                "settled_amount_lrd": str(receipt.settled_amount_lrd),
                "balance_lrd": str(invoice.balance_lrd),
            },
            headline=(
                f"{_actor_name(actor)} recorded {receipt.tendered_currency} {receipt.tendered_amount:,.2f} "
                f"(LRD {receipt.settled_amount_lrd:,.2f}) on {invoice.invoice_number}"
            ),
        )

    return _serialize_receipt(receipt)


def void_payment(receipt_id, payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        _invalid("reason", "Enter a mandatory reason for voiding this receipt.")

    config = _config()
    with transaction.atomic():
        receipt = (
            PaymentReceipt.objects.select_for_update()
            .select_related("invoice", "invoice__student", "invoice__student__campus", "invoice__academic_year")
            .filter(
                pk=_parse_uuid(receipt_id, "receipt_id"),
                invoice__student__in=_visible_students(memberships, actor),
            )
            .first()
        )
        if receipt is None:
            raise NotFound("Receipt not found.")
        if receipt.status == PaymentReceipt.Status.VOIDED:
            raise EnvelopeError(400, "already_voided", "This receipt has already been voided.")

        invoice = (
            StudentInvoice.objects.select_for_update()
            .select_related("student", "academic_year")
            .get(pk=receipt.invoice_id)
        )
        before_balance = str(invoice.balance_lrd)
        before_paid = str(invoice.paid_lrd)

        receipt.status = PaymentReceipt.Status.VOIDED
        receipt.void_reason = reason
        receipt.voided_by = actor
        receipt.voided_at = timezone.now()
        receipt.save(update_fields=["status", "void_reason", "voided_by", "voided_at"])

        _recompute_invoice(invoice)
        recalculate_exam_clearance(invoice.student, academic_year=invoice.academic_year, config=config)
        _sync_waec_fee_status(invoice.student, invoice.academic_year)

        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            campus_id=invoice.student.campus_id,
            app_scope="demo",
            module="finance",
            entity_type="PaymentReceipt",
            entity_id=str(receipt.pk),
            action="receipt_voided",
            before_json={
                "status": PaymentReceipt.Status.CONFIRMED,
                "paid_lrd": before_paid,
                "balance_lrd": before_balance,
            },
            after_json={
                "priority": "high",
                "status": PaymentReceipt.Status.VOIDED,
                "receipt_number": receipt.receipt_number,
                "void_reason": reason,
                "settled_amount_lrd": str(receipt.settled_amount_lrd),
                "paid_lrd": str(invoice.paid_lrd),
                "balance_lrd": str(invoice.balance_lrd),
            },
            headline=(
                f"[HIGH] {_actor_name(actor)} voided receipt {receipt.receipt_number} "
                f"(LRD {receipt.settled_amount_lrd:,.2f}): {reason}"
            ),
        )

    return _serialize_receipt(receipt)


def override_exam_clearance(payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    config = _config()
    student_id = _parse_uuid(payload.get("student_id"), "student_id")
    student = (
        _visible_students(memberships, actor)
        .select_related("campus")
        .filter(pk=student_id)
        .first()
    )
    if student is None:
        raise NotFound("Student not found.")

    raw_period_id = payload.get("marking_period_id")
    if raw_period_id:
        period = MarkingPeriod.objects.filter(pk=_parse_uuid(raw_period_id, "marking_period_id")).first()
        if period is None:
            raise NotFound("Marking period not found.")
    else:
        period = config.active_marking_period
        if period is None and config.academic_year_id:
            period = MarkingPeriod.objects.filter(academic_year=config.academic_year).order_by("semester", "code").first()
    if period is None:
        raise EnvelopeError(503, "marking_period_missing", "No active marking period configured.")

    mode = str(payload.get("status") or "").strip().lower()
    if mode not in {"auto", *ExamClearance.Status.values}:
        _invalid("status", "Status must be cleared, conditional, hold, or auto.")

    reason = str(payload.get("reason") or "").strip()
    if mode != "auto" and not reason:
        _invalid("reason", "Enter a reason for the manual clearance override.")

    expires_at = None
    raw_expires = str(payload.get("expires_at") or "").strip()
    if raw_expires and mode != "auto":
        parsed_dt = parse_datetime(raw_expires)
        if parsed_dt is not None:
            expires_at = timezone.make_aware(parsed_dt) if timezone.is_naive(parsed_dt) else parsed_dt
        else:
            parsed_d = parse_date(raw_expires)
            if parsed_d is None:
                _invalid("expires_at", "Enter a valid expiration date.")
            expires_at = timezone.make_aware(datetime.combine(parsed_d, time(23, 59, 59)))

    with transaction.atomic():
        clearance, _ = ExamClearance.objects.get_or_create(
            student=student,
            marking_period=period,
            defaults={"status": ExamClearance.Status.HOLD},
        )
        before = {"status": clearance.status, "is_manual_override": clearance.is_manual_override}

        if mode == "auto":
            clearance.is_manual_override = False
            clearance.override_reason = ""
            clearance.override_by = None
            clearance.expires_at = None
            clearance.status = compute_auto_clearance_status(
                student,
                academic_year=period.academic_year,
                marking_period=period,
                config=config,
            )
        else:
            clearance.is_manual_override = True
            clearance.override_reason = reason
            clearance.override_by = actor
            clearance.expires_at = expires_at
            clearance.status = mode

        clearance.save()
        write_audit_event(
            actor=actor,
            actor_name=_actor_name(actor),
            role=_actor_role(memberships),
            campus_id=student.campus_id,
            app_scope="demo",
            module="finance",
            entity_type="ExamClearance",
            entity_id=str(clearance.pk),
            action="clearance_override" if mode != "auto" else "clearance_auto_restored",
            before_json=before,
            after_json={
                "status": clearance.status,
                "is_manual_override": clearance.is_manual_override,
                "reason": clearance.override_reason,
                "expires_at": clearance.expires_at.isoformat() if clearance.expires_at else None,
            },
            headline=f"{_actor_name(actor)} set exam clearance for {student.full_name} to {clearance.status.upper()}",
        )

    return _clearance_payload(student, period_id=period.pk)


def build_receipt_pdf(receipt_id, memberships, actor):
    roles = _roles(memberships)
    if not (roles & (FINANCE_READ_ROLES | frozenset({STUDENT}))):
        raise PermissionDenied("Receipt PDFs are restricted to Finance staff, guardians, and students.")
    if _is_registrar_only(memberships):
        raise PermissionDenied("Receipt PDFs are restricted to Finance staff, guardians, and students.")
    config = _config()
    receipt_uid = _parse_uuid(receipt_id, "receipt_id")
    receipt = (
        PaymentReceipt.objects.select_related(
            "invoice",
            "invoice__student",
            "invoice__student__campus",
            "invoice__student__current_classroom",
            "invoice__academic_year",
            "recorded_by",
            "voided_by",
        )
        .filter(
            pk=receipt_uid,
            invoice__student__in=_visible_students(memberships, actor),
        )
        .first()
    )
    if receipt is None:
        existing = PaymentReceipt.objects.select_related("invoice__student").filter(pk=receipt_uid).first()
        if existing is not None and (PARENT in roles or STUDENT in roles):
            denied_role = PARENT if PARENT in roles else STUDENT
            headline = (
                f"Denied cross-parent access to receipt {existing.receipt_number}"
                if denied_role == PARENT
                else f"Denied cross-student access to receipt {existing.receipt_number}"
            )
            write_audit_event(
                actor=actor,
                role=denied_role,
                campus_id=existing.invoice.student.campus_id,
                app_scope="demo",
                module="portal",
                entity_type="payment_receipt",
                entity_id=str(existing.pk),
                action="portal_access_denied",
                headline=headline,
            )
            raise PermissionDenied("You do not have access to this payment receipt.")
        raise NotFound("Receipt not found.")

    invoice = receipt.invoice
    student = invoice.student
    clearance = _clearance_payload(student, period_id=config.active_marking_period_id)
    net_total = max(Decimal("0.00"), invoice.total_lrd - invoice.discount_lrd)
    context = {
        "school_name": config.school_name,
        "moe_code": config.moe_registration_code,
        "receipt": receipt,
        "method_label": METHOD_LABELS.get(receipt.method, receipt.get_method_display()),
        "invoice": invoice,
        "net_total_lrd": net_total,
        "student": student,
        "classroom_name": student.current_classroom.display_name if student.current_classroom_id else "—",
        "clearance": clearance,
        "recorded_by": _actor_name(receipt.recorded_by) if receipt.recorded_by_id else "Business Manager",
        "voided_by": _actor_name(receipt.voided_by) if receipt.voided_by_id else "",
        "generated_at": timezone.localtime(),
    }
    html = render_to_string("demo/finance/receipt.html", context)
    pdf_bytes = HTML(string=html).write_pdf()
    filename = f"{receipt.receipt_number}.pdf"
    return pdf_bytes, filename
