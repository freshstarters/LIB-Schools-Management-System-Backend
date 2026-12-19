"""Shared role-agnostic read payload builders for the Parent and Student portals."""

from datetime import date
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from demo.models import (
    AcademicYear,
    AttendanceRecord,
    ConductNote,
    ExamClearance,
    LibraryLoan,
    LibraryMaterial,
    MarkingPeriod,
    SchoolConfig,
    StudentBusAssignment,
    StudentInvoice,
    TermSummary,
    TimetableSlot,
    WaecCandidate,
)
from demo.service.finance_read import (
    ACTIVE_INVOICE,
    effective_clearance_status,
)
from demo.service.period_times import period_clock

PERIOD_ORDER = ("P1", "P2", "P3", "SEM1_EXAM", "P4", "P5", "P6", "SEM2_EXAM")
SEM1_PERIODS = ("P1", "P2", "P3", "SEM1_EXAM")
SEM2_PERIODS = ("P4", "P5", "P6", "SEM2_EXAM")
DAY_NAMES = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday"}


def get_school_config():
    config = (
        SchoolConfig.objects.select_related("academic_year", "active_marking_period")
        .order_by("id")
        .first()
    )
    if config is None:
        return SchoolConfig(
            school_name="Gojo Institute",
            lrd_per_usd=Decimal("192.00"),
            pass_threshold=Decimal("70.00"),
            honor_roll_threshold=Decimal("85.00"),
            marking_period_weight=Decimal("70.00"),
            semester_exam_weight=Decimal("30.00"),
            hold_blocks_portal_report_card=False,
        )
    return config


def active_academic_year(config):
    if config.academic_year_id:
        return config.academic_year
    return AcademicYear.objects.order_by("-is_current", "-label").first()


def school_meta_payload(config, year):
    return {
        "school_name": config.school_name,
        "lrd_per_usd": float(config.lrd_per_usd),
        "hold_blocks_portal_report_card": bool(config.hold_blocks_portal_report_card),
        "academic_year": year.label if year else None,
        "active_marking_period": (
            config.active_marking_period.code if config.active_marking_period_id else None
        ),
    }


def report_card_gate(student, config, marking_period=None):
    clearance_row = None
    if marking_period is not None:
        clearance_row = ExamClearance.objects.filter(
            student=student, marking_period=marking_period
        ).first()
    if clearance_row is None and config.active_marking_period_id:
        clearance_row = ExamClearance.objects.filter(
            student=student, marking_period_id=config.active_marking_period_id
        ).first()
    if clearance_row is None:
        clearance_row = (
            ExamClearance.objects.filter(student=student).order_by("-updated_at").first()
        )
    status = effective_clearance_status(clearance_row) if clearance_row else None
    blocked = bool(
        config.hold_blocks_portal_report_card and status == ExamClearance.Status.HOLD
    )
    reason = (
        "Report card PDF downloads are temporarily withheld because exam clearance is on Hold. "
        "Please contact the Business Manager to resolve your balance."
        if blocked
        else ""
    )
    return {
        "blocked": blocked,
        "reason": reason,
        "clearance_status": status,
        "hold_blocks_portal_report_card": bool(config.hold_blocks_portal_report_card),
    }


def waec_payload(student, year):
    if year is None:
        return None
    candidate = WaecCandidate.objects.filter(student=student, academic_year=year).first()
    if candidate is None:
        return None
    return {
        "id": str(candidate.pk),
        "exam_level": candidate.exam_level,
        "exam_level_label": candidate.get_exam_level_display(),
        "candidate_number": candidate.candidate_number,
        "registered_subjects": list(candidate.registered_subjects or []),
        "lab_practical_complete": bool(candidate.lab_practical_complete),
        "mock_avg": float(candidate.mock_avg) if candidate.mock_avg is not None else None,
        "exam_fee_status": candidate.exam_fee_status,
        "exam_fee_status_label": candidate.get_exam_fee_status_display(),
        "documents_complete": bool(candidate.documents_complete),
        "missing_document_label": candidate.missing_document_label,
        "readiness_status": candidate.readiness_status,
        "readiness_status_label": candidate.get_readiness_status_display(),
        "notes": candidate.notes,
    }


def marking_periods_payload(year):
    periods = []
    if year is None:
        return periods
    period_map = {mp.code: mp for mp in MarkingPeriod.objects.filter(academic_year=year)}
    for code in PERIOD_ORDER:
        mp = period_map.get(code)
        if mp is not None:
            periods.append(
                {
                    "id": str(mp.pk),
                    "code": mp.code,
                    "label": mp.get_code_display(),
                    "semester": mp.semester,
                    "is_locked": bool(mp.is_locked),
                }
            )
    return periods


def term_summary_payload(student, classroom):
    if classroom is None:
        return None
    ts = TermSummary.objects.filter(student=student, classroom=classroom).first()
    if ts is None:
        return None
    return {
        "sem1_avg": float(ts.sem1_avg) if ts.sem1_avg is not None else None,
        "sem2_avg": float(ts.sem2_avg) if ts.sem2_avg is not None else None,
        "yearly_avg": float(ts.yearly_avg) if ts.yearly_avg is not None else None,
        "rank": ts.rank,
        "standing": ts.standing,
        "standing_label": ts.get_standing_display() if ts.standing else None,
    }


def student_attendance_counts(student):
    base_qs = AttendanceRecord.objects.filter(student=student)
    present_count = base_qs.filter(status=AttendanceRecord.Status.PRESENT).count()
    late_count = base_qs.filter(status=AttendanceRecord.Status.LATE).count()
    absent_count = base_qs.filter(status=AttendanceRecord.Status.ABSENT).count()
    excused_count = base_qs.filter(status=AttendanceRecord.Status.EXCUSED).count()
    return {
        "attendance_pct": (
            float(student.attendance_pct) if student.attendance_pct is not None else None
        ),
        "yearly_attendance_pct": (
            float(student.yearly_attendance_pct)
            if student.yearly_attendance_pct is not None
            else None
        ),
        "present": present_count,
        "late": late_count,
        "absent": absent_count,
        "excused": excused_count,
        "total": present_count + late_count + absent_count + excused_count,
    }


def student_attendance_summary_and_records(student, params=None, *, limit=120):
    params = params or {}
    base_qs = AttendanceRecord.objects.filter(student=student).select_related(
        "session",
        "session__classroom",
    )
    summary = student_attendance_counts(student)

    filtered = base_qs
    status = str(params.get("status") or "").strip()
    if status:
        filtered = filtered.filter(status__iexact=status)
    raw_from = str(params.get("from_date") or "").strip()
    if raw_from:
        try:
            filtered = filtered.filter(session__date__gte=date.fromisoformat(raw_from))
        except ValueError:
            raise ValidationError({"from_date": ["Use YYYY-MM-DD format."]}) from None
    raw_to = str(params.get("to_date") or "").strip()
    if raw_to:
        try:
            filtered = filtered.filter(session__date__lte=date.fromisoformat(raw_to))
        except ValueError:
            raise ValidationError({"to_date": ["Use YYYY-MM-DD format."]}) from None

    rows = [
        {
            "id": str(row.pk),
            "date": row.session.date.isoformat(),
            "classroom_name": row.session.classroom.display_name,
            "status": row.status,
            "arrival_time": row.arrival_time.strftime("%H:%M") if row.arrival_time else None,
            "remark": row.remark,
        }
        for row in filtered.order_by("-session__date", "-created_at")[:limit]
    ]
    return summary, rows


def student_fees_payload(student, config):
    invoices_qs = (
        StudentInvoice.objects.filter(student=student)
        .exclude(status=StudentInvoice.Status.VOID)
        .select_related("academic_year")
        .prefetch_related("receipts__recorded_by")
        .order_by("-created_at")
    )

    total_billed = Decimal("0.00")
    total_paid = Decimal("0.00")
    total_balance = Decimal("0.00")
    total_credit = Decimal("0.00")
    invoices = []
    receipts = []

    for inv in invoices_qs:
        net_total = max(Decimal("0.00"), inv.total_lrd - inv.discount_lrd)
        if inv.status in ACTIVE_INVOICE:
            total_billed += net_total
            total_paid += inv.paid_lrd
            total_balance += inv.balance_lrd
            total_credit += inv.credit_lrd
        invoices.append(
            {
                "id": str(inv.pk),
                "invoice_number": inv.invoice_number,
                "academic_year": inv.academic_year.label if inv.academic_year_id else "",
                "session": inv.session,
                "itemized": inv.itemized or {},
                "total_lrd": float(inv.total_lrd),
                "discount_lrd": float(inv.discount_lrd),
                "net_total_lrd": float(net_total),
                "paid_lrd": float(inv.paid_lrd),
                "balance_lrd": float(inv.balance_lrd),
                "credit_lrd": float(inv.credit_lrd),
                "status": inv.status,
                "status_label": inv.get_status_display(),
                "due_date": inv.due_date.isoformat() if inv.due_date else None,
            }
        )
        for rec in inv.receipts.all():
            receipts.append(
                {
                    "id": str(rec.pk),
                    "receipt_number": rec.receipt_number,
                    "invoice_id": str(inv.pk),
                    "invoice_number": inv.invoice_number,
                    "method": rec.method,
                    "method_label": rec.get_method_display(),
                    "tendered_currency": rec.tendered_currency,
                    "tendered_amount": float(rec.tendered_amount),
                    "fx_rate_lrd_per_usd": float(rec.fx_rate_lrd_per_usd),
                    "settled_amount_lrd": float(rec.settled_amount_lrd),
                    "status": rec.status,
                    "status_label": rec.get_status_display(),
                    "reference_number": rec.reference_number,
                    "paid_at": rec.paid_at.isoformat(),
                    "pdf_url": f"/api/demo/v1/fees/receipts/{rec.pk}.pdf",
                }
            )

    receipts.sort(key=lambda row: row["paid_at"], reverse=True)
    clearance_gate = report_card_gate(student, config)

    return {
        "lrd_per_usd": float(config.lrd_per_usd),
        "summary": {
            "total_billed_lrd": float(total_billed),
            "total_paid_lrd": float(total_paid),
            "total_balance_lrd": float(total_balance),
            "total_credit_lrd": float(total_credit),
        },
        "clearance": clearance_gate,
        "invoices": invoices,
        "receipts": receipts,
    }


def student_timetable_payload(student):
    classroom = student.current_classroom
    slots = []
    if classroom is not None:
        session_mode = classroom.session
        rows = (
            TimetableSlot.objects.filter(classroom=classroom)
            .select_related("subject", "teacher")
            .order_by("day_of_week", "period_number")
        )
        for slot in rows:
            clock = period_clock(session_mode, slot.period_number)
            time_range = f"{clock['starts_at']}–{clock['ends_at']}" if clock else ""
            slots.append(
                {
                    "id": str(slot.pk),
                    "day_of_week": slot.day_of_week,
                    "day_name": DAY_NAMES.get(slot.day_of_week, ""),
                    "period_number": slot.period_number,
                    "period_label": f"Period {slot.period_number}",
                    "time_range": time_range,
                    "subject_name": slot.subject.name if slot.subject_id else "",
                    "subject_code": slot.subject.code if slot.subject_id else "",
                    "teacher_name": slot.teacher.display_name if slot.teacher_id else "TBA",
                    "room_label": classroom.room_label or classroom.display_name,
                }
            )

    return {
        "classroom_name": classroom.display_name if classroom else None,
        "session": classroom.session if classroom else None,
        "slots": slots,
    }


def student_bus_summary(student, year):
    if year is None:
        return None
    ba = (
        StudentBusAssignment.objects.filter(student=student, academic_year=year)
        .select_related("route", "stop")
        .first()
    )
    if ba is None:
        return None
    return {
        "route_code": ba.route.code,
        "route_name": ba.route.name,
        "stop_name": ba.stop.stop_name,
        "pickup_time": ba.stop.pickup_time.strftime("%H:%M") if ba.stop.pickup_time else None,
        "dropoff_time": ba.stop.dropoff_time.strftime("%H:%M") if ba.stop.dropoff_time else None,
        "driver_name": ba.route.driver_name,
        "driver_phone": ba.route.driver_phone,
    }


def student_transport_payload(student, year):
    assignment_payload = None
    if year is not None:
        assignment = (
            StudentBusAssignment.objects.filter(student=student, academic_year=year)
            .select_related("route", "route__campus", "stop")
            .first()
        )
        if assignment is not None:
            route = assignment.route
            stops = [
                {
                    "id": str(stop.pk),
                    "order": stop.order,
                    "stop_name": stop.stop_name,
                    "pickup_time": stop.pickup_time.strftime("%H:%M") if stop.pickup_time else None,
                    "dropoff_time": (
                        stop.dropoff_time.strftime("%H:%M") if stop.dropoff_time else None
                    ),
                    "is_assigned_stop": stop.pk == assignment.stop_id,
                }
                for stop in route.stops.order_by("order")
            ]
            assignment_payload = {
                "id": str(assignment.pk),
                "academic_year": year.label,
                "route_code": route.code,
                "route_name": route.name,
                "campus_name": route.campus.name if route.campus_id else "",
                "vehicle_plate": route.vehicle_plate,
                "driver_name": route.driver_name,
                "driver_phone": route.driver_phone,
                "conductor_name": route.conductor_name,
                "conductor_phone": route.conductor_phone,
                "assigned_stop": {
                    "id": str(assignment.stop.pk),
                    "order": assignment.stop.order,
                    "stop_name": assignment.stop.stop_name,
                    "pickup_time": (
                        assignment.stop.pickup_time.strftime("%H:%M")
                        if assignment.stop.pickup_time
                        else None
                    ),
                    "dropoff_time": (
                        assignment.stop.dropoff_time.strftime("%H:%M")
                        if assignment.stop.dropoff_time
                        else None
                    ),
                },
                "stops": stops,
            }
    return assignment_payload


def student_library_counts(student):
    active_loans_count = LibraryLoan.objects.filter(
        borrower_student=student,
        status__in=[LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE],
    ).count()
    overdue_loans_count = LibraryLoan.objects.filter(
        borrower_student=student,
        status=LibraryLoan.Status.OVERDUE,
    ).count()
    return {
        "active_loans": active_loans_count,
        "overdue_loans": overdue_loans_count,
    }


def student_library_payload(student):
    today = timezone.localdate()

    loans = []
    for loan in (
        LibraryLoan.objects.filter(borrower_student=student)
        .select_related("book")
        .order_by("-issued_at")
    ):
        effective_status = loan.status
        if (
            effective_status == LibraryLoan.Status.ISSUED
            and loan.due_date
            and loan.due_date < today
        ):
            effective_status = LibraryLoan.Status.OVERDUE
        loans.append(
            {
                "id": str(loan.pk),
                "book_code": loan.book.code,
                "book_title": loan.book.title,
                "book_author": loan.book.author,
                "shelf_location": loan.book.shelf_location,
                "issued_at": loan.issued_at.isoformat(),
                "due_date": loan.due_date.isoformat(),
                "returned_at": loan.returned_at.isoformat() if loan.returned_at else None,
                "status": effective_status,
                "notes": loan.notes,
            }
        )

    materials = []
    classroom = student.current_classroom
    if classroom is not None and classroom.grade_level_id:
        mat_qs = (
            LibraryMaterial.objects.filter(grade_level_id=classroom.grade_level_id)
            .select_related("subject", "grade_level", "department")
            .order_by("-created_at", "title")
        )
        if classroom.department_id:
            mat_qs = mat_qs.filter(
                Q(department__isnull=True) | Q(department_id=classroom.department_id)
            )
        else:
            mat_qs = mat_qs.filter(department__isnull=True)

        for mat in mat_qs:
            materials.append(
                {
                    "id": str(mat.pk),
                    "title": mat.title,
                    "subject_name": mat.subject.name,
                    "grade_name": mat.grade_level.name,
                    "department_name": mat.department.name if mat.department_id else None,
                    "original_filename": mat.original_filename,
                    "file_size": mat.file_size,
                    "created_at": mat.created_at.isoformat(),
                    "file_url": f"/api/demo/v1/library/materials/{mat.pk}/file/",
                    "download_url": f"/api/demo/v1/library/materials/{mat.pk}/file/?download=1",
                }
            )

    return {
        "loans": loans,
        "materials": materials,
    }


def recent_conduct_payload(student, *, limit=3):
    return [
        {
            "id": str(note.pk),
            "note_type": note.note_type,
            "note_type_label": note.get_note_type_display(),
            "severity": note.severity,
            "description": note.description,
            "created_at": note.created_at.isoformat(),
        }
        for note in ConductNote.objects.filter(student=student)[:limit]
    ]
