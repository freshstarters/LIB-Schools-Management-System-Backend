"""Role-scoped Principal Dashboard aggregates."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PRINCIPAL,
    REGISTRAR,
    SUPPORT,
    TEACHER,
    VP_ADMINISTRATION,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.service.audit_service import latest_headline
from demo.models import (
    AdmissionApplicant,
    AttendanceRecord,
    MarkingPeriod,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentInvoice,
    WaecCandidate,
)
from demo.service import student_service as students
from demo.service import timetable_service as timetable
from demo.service.attendance_service import PRESENT_LIKE, ROSTER_STATUSES
from demo.service.finance_read import balance_lrd, clearance_label

CATCHMENT_ZONES = (
    "Sinkor & Central",
    "Congo Town & Old Road",
    "Paynesville & ELWA",
    "Gardnersville & Bushrod",
)
FINANCE_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})
DASHBOARD_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
        BUSINESS_MANAGER,
        TEACHER,
        SUPPORT,
    }
)
METHOD_KEYS = (
    ("lonestar_mtn_momo", "Lonestar MTN MoMo"),
    ("orange_money", "Orange Money"),
    ("bank_deposit", "Bank Deposit"),
    ("cash", "Cash"),
)
SEM1_CODES = (
    MarkingPeriod.Code.P1,
    MarkingPeriod.Code.P2,
    MarkingPeriod.Code.P3,
)
ALL_CODES = (
    MarkingPeriod.Code.P1,
    MarkingPeriod.Code.P2,
    MarkingPeriod.Code.P3,
    MarkingPeriod.Code.P4,
    MarkingPeriod.Code.P5,
    MarkingPeriod.Code.P6,
)


def _roles(memberships):
    return {row.role for row in memberships}


def _assert_dashboard(memberships):
    if not _roles(memberships).intersection(DASHBOARD_ROLES):
        raise PermissionDenied()


def _can_see_finance(memberships):
    return bool(_roles(memberships).intersection(FINANCE_ROLES))


def _config():
    return SchoolConfig.objects.select_related(
        "academic_year",
        "active_marking_period",
    ).first()


def _visible_students(memberships):
    return students.students_for_actor(memberships).filter(status__in=ROSTER_STATUSES)


def _greeting_name(actor):
    if actor is None:
        return ""
    return (actor.display_name or actor.email or "").strip()


def _attendance_rate(student_ids, start_date, end_date):
    if not student_ids:
        return 0.0
    query = AttendanceRecord.objects.filter(
        student_id__in=student_ids,
        session__date__gte=start_date,
        session__date__lte=end_date,
        session__locked_at__isnull=False,
    )
    total = query.count()
    if not total:
        return 0.0
    present = query.filter(status__in=PRESENT_LIKE).count()
    return round(100.0 * present / total, 1)


def _collection_rate(student_ids, start_date, end_date):
    if not student_ids:
        return 0.0
    invoices = StudentInvoice.objects.filter(
        student_id__in=student_ids,
        status__in={
            StudentInvoice.Status.OPEN,
            StudentInvoice.Status.PARTIAL,
            StudentInvoice.Status.PAID,
        },
        created_at__date__lte=end_date,
    )
    total = invoices.aggregate(v=Coalesce(Sum("total_lrd"), Decimal("0")))["v"] or Decimal("0")
    if total <= 0:
        return 0.0
    paid = (
        PaymentReceipt.objects.filter(
            invoice__student_id__in=student_ids,
            status=PaymentReceipt.Status.CONFIRMED,
            paid_at__date__gte=start_date,
            paid_at__date__lte=end_date,
        ).aggregate(v=Coalesce(Sum("settled_amount_lrd"), Decimal("0")))["v"]
        or Decimal("0")
    )
    return round(float(100 * paid / total), 1)


def _period_series(memberships, codes):
    config = _config()
    year = None if config is None else config.academic_year
    student_ids = list(_visible_students(memberships).values_list("pk", flat=True))
    periods = []
    if year is not None:
        periods = list(
            MarkingPeriod.objects.filter(academic_year=year, code__in=codes).order_by("code")
        )
    by_code = {row.code: row for row in periods}
    series = []
    for code in codes:
        period = by_code.get(code)
        label = code
        attendance = 0.0
        collection = 0.0
        if period is not None and period.start_date and period.end_date:
            label = period.code
            attendance = _attendance_rate(student_ids, period.start_date, period.end_date)
            if _can_see_finance(memberships):
                collection = _collection_rate(student_ids, period.start_date, period.end_date)
        series.append(
            {
                "label": label,
                "attendance_pct": attendance,
                "collection_pct": collection,
            }
        )
    return series


def _waec_queryset(memberships, config=None):
    config = _config() if config is None else config
    query = WaecCandidate.objects.filter(student__in=_visible_students(memberships))
    if config is not None and config.academic_year_id:
        query = query.filter(academic_year=config.academic_year)
    return query


def _waec_series(memberships):
    query = _waec_queryset(memberships)
    total = query.count()
    ready = query.filter(readiness_status=WaecCandidate.Readiness.READY).count()
    fee_pending = query.filter(
        exam_fee_status__in={
            WaecCandidate.FeeStatus.UNPAID,
            WaecCandidate.FeeStatus.PARTIAL,
        }
    ).count()
    docs_missing = query.filter(documents_complete=False).count()
    ready_pct = 0.0 if not total else round(100.0 * ready / total, 1)
    return [
        {"label": "Ready", "attendance_pct": ready_pct, "collection_pct": ready_pct},
        {
            "label": "Fee Pending",
            "attendance_pct": 0.0 if not total else round(100.0 * fee_pending / total, 1),
            "collection_pct": 0.0,
        },
        {
            "label": "Docs Missing",
            "attendance_pct": 0.0 if not total else round(100.0 * docs_missing / total, 1),
            "collection_pct": 0.0,
        },
    ]


def _cashflow_window(memberships, window):
    today = timezone.localdate()
    if window == "week":
        start = today - timedelta(days=today.weekday())
    elif window == "term":
        config = _config()
        period = None if config is None else config.active_marking_period
        if period is not None and period.start_date:
            start = period.start_date
        else:
            start = today.replace(month=1, day=1)
    else:
        start = today.replace(day=1)
    query = PaymentReceipt.objects.filter(
        status=PaymentReceipt.Status.CONFIRMED,
        paid_at__date__gte=start,
        paid_at__date__lte=today,
        invoice__student__in=_visible_students(memberships),
    )
    total = query.aggregate(v=Coalesce(Sum("settled_amount_lrd"), Decimal("0")))["v"] or Decimal(
        "0"
    )
    by_method = {
        row["method"]: row["amount"]
        for row in query.values("method").annotate(
            amount=Coalesce(Sum("settled_amount_lrd"), Decimal("0"))
        )
    }
    methods = []
    for key, label in METHOD_KEYS:
        amount = float(by_method.get(key, Decimal("0")))
        pct = 0.0 if total <= 0 else round(100.0 * amount / float(total), 1)
        methods.append({"method": key, "label": label, "amount_lrd": amount, "pct": pct})
    return {
        "total_lrd": float(total),
        "methods": methods,
        "start_date": start.isoformat(),
        "end_date": today.isoformat(),
    }


def _enrollment(memberships):
    query = _visible_students(memberships)
    total = query.count()
    campuses = list(
        query.values("campus_id", "campus__name")
        .annotate(count=Count("id"))
        .order_by("campus__name")
    )
    divisions = list(
        query.values("current_classroom__grade_level__division__name")
        .annotate(count=Count("id"))
        .order_by("current_classroom__grade_level__division__name")
    )
    return {
        "total": total,
        "campuses": [
            {
                "campus_id": str(row["campus_id"]),
                "name": row["campus__name"],
                "count": row["count"],
            }
            for row in campuses
        ],
        "divisions": [
            {
                "name": row["current_classroom__grade_level__division__name"] or "Unassigned",
                "count": row["count"],
            }
            for row in divisions
            if row["count"]
        ],
    }


def _attendance_today(memberships):
    today = timezone.localdate()
    student_ids = list(_visible_students(memberships).values_list("pk", flat=True))
    records = AttendanceRecord.objects.filter(
        student_id__in=student_ids,
        session__date=today,
        session__locked_at__isnull=False,
    )
    total = records.count()
    present = records.filter(status__in=PRESENT_LIKE).count()
    rate = 0.0 if not total else round(100.0 * present / total, 1)
    return {"rate_pct": rate, "present": present, "total": total, "date": today.isoformat()}


def _tuition(memberships):
    students_qs = _visible_students(memberships)
    invoices = StudentInvoice.objects.filter(
        student__in=students_qs,
        status__in={
            StudentInvoice.Status.OPEN,
            StudentInvoice.Status.PARTIAL,
            StudentInvoice.Status.PAID,
        },
    )
    collected = invoices.aggregate(v=Coalesce(Sum("paid_lrd"), Decimal("0")))["v"] or Decimal("0")
    outstanding = invoices.aggregate(v=Coalesce(Sum("balance_lrd"), Decimal("0")))["v"] or Decimal(
        "0"
    )
    config = _config()
    period_id = None if config is None or config.active_marking_period_id is None else config.active_marking_period_id
    holds = 0
    if period_id:
        from demo.models import ExamClearance

        holds = ExamClearance.objects.filter(
            student__in=students_qs,
            marking_period_id=period_id,
            status=ExamClearance.Status.HOLD,
        ).count()
    return {
        "collected_lrd": float(collected),
        "outstanding_lrd": float(outstanding),
        "exam_hold_count": holds,
    }


def _alerts(memberships):
    uncovered, uncovered_count = timetable.uncovered_slots(memberships)
    config = _config()
    waec_qs = _waec_queryset(memberships, config=config)
    unpaid = [
        {
            "student_id": str(row.student_id),
            "student_name": row.student.full_name,
            "exam_level": row.exam_level,
            "fee_status": row.exam_fee_status,
        }
        for row in waec_qs.filter(
            exam_fee_status__in={
                WaecCandidate.FeeStatus.UNPAID,
                WaecCandidate.FeeStatus.PARTIAL,
            }
        ).select_related("student")[:8]
    ]
    missing_docs = [
        {
            "student_id": str(row.student_id),
            "student_name": row.student.full_name,
            "label": row.missing_document_label or "Missing documents",
        }
        for row in waec_qs.filter(documents_complete=False).select_related("student")[:8]
    ]
    holds = []
    if config and config.active_marking_period_id:
        from demo.models import ExamClearance

        holds = [
            {
                "student_id": str(row.student_id),
                "student_name": row.student.full_name,
                "status": row.status,
            }
            for row in ExamClearance.objects.filter(
                student__in=_visible_students(memberships),
                marking_period_id=config.active_marking_period_id,
                status=ExamClearance.Status.HOLD,
            ).select_related("student")[:8]
        ]
    return {
        "uncovered_slots": uncovered[:8],
        "uncovered_count": uncovered_count,
        "waec_unpaid": unpaid,
        "waec_missing_docs": missing_docs,
        "clearance_holds": holds,
    }


def _catchment(memberships):
    counts = defaultdict(int)
    for zone in (
        _visible_students(memberships)
        .exclude(catchment_zone="")
        .values_list("catchment_zone", flat=True)
    ):
        counts[zone] += 1
    blank = _visible_students(memberships).filter(Q(catchment_zone="") | Q(catchment_zone__isnull=True)).count()
    if blank:
        counts["Unspecified"] += blank
    total = sum(counts.values()) or 1
    zones = []
    for name in CATCHMENT_ZONES:
        count = counts.pop(name, 0)
        zones.append(
            {
                "name": name,
                "count": count,
                "pct": round(100.0 * count / total, 1),
            }
        )
    for name, count in sorted(counts.items()):
        zones.append({"name": name, "count": count, "pct": round(100.0 * count / total, 1)})
    return zones


def _watchlist(memberships):
    config = _config()
    period_id = None if config is None else config.active_marking_period_id
    rows = list(
        _visible_students(memberships)
        .filter(Q(status=Student.Status.AT_RISK) | Q(is_waec_candidate=True))
        .order_by("full_name")[:12]
    )
    if len(rows) < 8:
        extra = list(
            _visible_students(memberships)
            .exclude(pk__in=[row.pk for row in rows])
            .order_by("-updated_at")[: 8 - len(rows)]
        )
        rows.extend(extra)
    out = []
    for student in rows:
        classroom = student.current_classroom
        grade = classroom.grade_level if classroom else None
        out.append(
            {
                "id": str(student.pk),
                "full_name": student.full_name,
                "student_code": student.student_code,
                "grade": None if grade is None else grade.name,
                "homeroom": None if classroom is None else classroom.display_name,
                "yearly_avg_pct": None,
                "lrd_balance_lrd": balance_lrd(student) if _can_see_finance(memberships) else None,
                "exam_clearance": clearance_label(student, period_id),
            }
        )
    return out


def build_dashboard(memberships, actor=None):
    _assert_dashboard(memberships)
    config = _config()
    finance = _can_see_finance(memberships)
    enrollment = _enrollment(memberships)
    attendance = _attendance_today(memberships)
    open_admissions = AdmissionApplicant.objects.exclude(
        stage__in={
            AdmissionApplicant.Stage.ENROLLED,
            AdmissionApplicant.Stage.WAITLISTED,
            AdmissionApplicant.Stage.DECLINED,
        }
    ).count()
    waec_ready = _waec_queryset(memberships, config=config).filter(
        readiness_status=WaecCandidate.Readiness.READY,
    ).count()
    exclude_modules = None if finance else ("fees", "finance")
    try:
        from demo.service.audit_service import AUDIT_ROLES, scoped_audit_queryset

        if _roles(memberships).intersection(AUDIT_ROLES):
            audit = latest_headline(queryset=scoped_audit_queryset(memberships))
        else:
            audit = latest_headline(app_scope="demo", exclude_modules=exclude_modules)
    except Exception:
        audit = latest_headline(app_scope="demo", exclude_modules=exclude_modules)
    payload = {
        "meta": {
            "school_name": None if config is None else config.school_name,
            "academic_year": (
                None
                if config is None or config.academic_year is None
                else config.academic_year.label
            ),
            "greeting_name": _greeting_name(actor),
            "lrd_per_usd": None if config is None else float(config.lrd_per_usd),
            "can_see_finance": finance,
        },
        "kpis": {
            "enrollment": enrollment,
            "attendance_today": attendance,
            "open_admissions": open_admissions,
            "waec_ready": waec_ready,
        },
        "combo": {
            "sem1": _period_series(memberships, SEM1_CODES),
            "all": _period_series(memberships, ALL_CODES),
            "waec": _waec_series(memberships),
        },
        "alerts": _alerts(memberships),
        "catchment": _catchment(memberships),
        "watchlist": _watchlist(memberships),
        "audit_headline": audit,
    }
    if finance:
        payload["kpis"]["tuition"] = _tuition(memberships)
        payload["cashflow"] = {
            "week": _cashflow_window(memberships, "week"),
            "month": _cashflow_window(memberships, "month"),
            "term": _cashflow_window(memberships, "term"),
            "lrd_per_usd": None if config is None else float(config.lrd_per_usd),
        }
    else:
        payload["kpis"]["tuition"] = None
        payload["cashflow"] = None
    return payload
