"""Read helpers for invoice balances and exam clearance."""

from decimal import Decimal

from django.db.models import Prefetch, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from demo.models import ExamClearance, StudentInvoice

ACTIVE_INVOICE = frozenset(
    {
        StudentInvoice.Status.OPEN,
        StudentInvoice.Status.PARTIAL,
        StudentInvoice.Status.OVERDUE,
        StudentInvoice.Status.PAID,
        StudentInvoice.Status.WAIVED,
    }
)


def invoice_prefetch():
    return Prefetch(
        "invoices",
        queryset=StudentInvoice.objects.filter(status__in=ACTIVE_INVOICE).order_by(
            "-created_at"
        ),
        to_attr="active_invoices",
    )


def clearance_prefetch(marking_period_id=None):
    query = ExamClearance.objects.select_related("marking_period").order_by("-updated_at")
    if marking_period_id:
        query = query.filter(marking_period_id=marking_period_id)
    return Prefetch("exam_clearances", queryset=query, to_attr="clearance_rows")


def balance_lrd(student):
    rows = getattr(student, "active_invoices", None)
    if rows is not None:
        total = sum((row.balance_lrd for row in rows), Decimal("0"))
        return float(total)
    total = (
        StudentInvoice.objects.filter(student=student, status__in=ACTIVE_INVOICE).aggregate(
            total=Coalesce(Sum("balance_lrd"), Decimal("0"))
        )["total"]
        or Decimal("0")
    )
    return float(total)


def effective_clearance_status(row, *, now=None):
    if row is None:
        return None
    if row.is_manual_override and row.expires_at is not None:
        check_now = now or timezone.now()
        if row.expires_at <= check_now:
            from demo.service.finance_service import compute_auto_clearance_status

            return compute_auto_clearance_status(
                row.student,
                marking_period=row.marking_period,
            )
    return row.status


def clearance_label(student, marking_period_id=None):
    rows = getattr(student, "clearance_rows", None)
    if rows is not None:
        for row in rows:
            if marking_period_id is None or row.marking_period_id == marking_period_id:
                return effective_clearance_status(row)
        return None
    query = ExamClearance.objects.filter(student=student).select_related("marking_period", "student")
    if marking_period_id:
        query = query.filter(marking_period_id=marking_period_id)
    row = query.order_by("-updated_at").first()
    return effective_clearance_status(row)


def family_balance_lrd(guardian):
    total = (
        StudentInvoice.objects.filter(
            student__guardian_links__guardian=guardian,
            status__in=ACTIVE_INVOICE,
        )
        .distinct()
        .aggregate(total=Coalesce(Sum("balance_lrd"), Decimal("0")))["total"]
        or Decimal("0")
    )
    return float(total)
