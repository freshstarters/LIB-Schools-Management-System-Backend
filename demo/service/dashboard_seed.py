"""Idempotent dashboard domain seed for manual Principal Dashboard testing."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from core.models import RoleMembership, User
from core.service.audit_service import write_audit_event
from demo.models import (
    AttendanceRecord,
    AttendanceSession,
    Campus,
    Classroom,
    Division,
    ExamClearance,
    FeeSchedule,
    GradeLevel,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentInvoice,
    TeacherAbsence,
    TimetableSlot,
    WaecCandidate,
)
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.campus_ops_seed import (
    seed_applicants,
    seed_communications,
    seed_transport_routes,
)
from demo.service.dashboard_service import CATCHMENT_ZONES
from demo.service.finance_service import (
    recalculate_exam_clearance,
    schedule_itemized_dict,
)
from demo.service.library_seed import (
    seed_books,
    seed_library_loans_and_materials,
)
from demo.service.waec_service import apply_readiness

TUITION_LRD = Decimal("192000.00")
BATCH = 400

DIVISION_SCHEDULE_AMOUNTS = {
    "ece": {
        "morning": (Decimal("75000.00"), Decimal("8000.00"), Decimal("12000.00"), Decimal("0.00"), Decimal("4000.00"), Decimal("3000.00"), Decimal("2500.00")),
        "evening": (Decimal("60000.00"), Decimal("6500.00"), Decimal("10000.00"), Decimal("0.00"), Decimal("3000.00"), Decimal("2000.00"), Decimal("2000.00")),
    },
    "elementary": {
        "morning": (Decimal("95000.00"), Decimal("10000.00"), Decimal("15000.00"), Decimal("0.00"), Decimal("5000.00"), Decimal("4500.00"), Decimal("3000.00")),
        "evening": (Decimal("76000.00"), Decimal("8000.00"), Decimal("12000.00"), Decimal("0.00"), Decimal("4000.00"), Decimal("3500.00"), Decimal("2500.00")),
    },
    "junior-high": {
        "morning": (Decimal("125000.00"), Decimal("12000.00"), Decimal("18000.00"), Decimal("10000.00"), Decimal("6000.00"), Decimal("6500.00"), Decimal("3500.00")),
        "evening": (Decimal("100000.00"), Decimal("9500.00"), Decimal("14500.00"), Decimal("10000.00"), Decimal("4500.00"), Decimal("5000.00"), Decimal("3000.00")),
    },
    "senior-high": {
        "morning": (Decimal("148000.00"), Decimal("15000.00"), Decimal("22000.00"), Decimal("18000.00"), Decimal("7500.00"), Decimal("9000.00"), Decimal("4000.00")),
        "evening": (Decimal("118000.00"), Decimal("12000.00"), Decimal("18000.00"), Decimal("18000.00"), Decimal("6000.00"), Decimal("7000.00"), Decimal("3500.00")),
    },
}


def seed_dashboard_domain():
    config = SchoolConfig.objects.select_related(
        "academic_year",
        "active_marking_period",
    ).first()
    if config is None or config.academic_year is None:
        return {"skipped": "school_profile"}
    year = config.academic_year
    period = config.active_marking_period
    fx = config.lrd_per_usd
    today = timezone.localdate()
    with transaction.atomic():
        catchment = _seed_catchment()
        attendance = _seed_today_attendance(today)
        uncovered = _seed_uncovered(today)
        schedules = _seed_fee_schedules(year)
        invoices = _seed_invoices(year, period, fx, today, config)
        waec = _seed_waec(year, config.pass_threshold)
        applicants = seed_applicants()
        books = seed_books()
        library_ops = seed_library_loans_and_materials(today)
        transport = seed_transport_routes(year)
        communications = seed_communications()
        audit = _seed_audit()
    return {
        "catchment": catchment,
        "attendance": attendance,
        "uncovered": uncovered,
        "schedules": schedules,
        "invoices": invoices,
        "waec": waec,
        "applicants": applicants,
        "books": books,
        "library_ops": library_ops,
        "transport": transport,
        "communications": communications,
        "audit": audit,
        "seed_school_day": str(_seed_school_day(today)),
    }


def _seed_catchment():
    updated = 0
    students = list(
        Student.objects.filter(status__in=ROSTER_STATUSES)
        .order_by("student_code")
        .only("id", "catchment_zone")
    )
    for index, student in enumerate(students):
        zone = CATCHMENT_ZONES[index % len(CATCHMENT_ZONES)]
        if student.catchment_zone != zone:
            student.catchment_zone = zone
            updated += 1
    if updated:
        Student.objects.bulk_update(students, ["catchment_zone"], batch_size=BATCH)
    return updated


def _seed_school_day(today):
    """Today on Monday–Friday; next Monday on Saturday or Sunday."""
    if today.weekday() < 5:
        return today
    return today + timedelta(days=(7 - today.weekday()))


def _first_roster_classroom(campus):
    from demo.service.classroom_seed import classroom_order

    return (
        Classroom.objects.filter(campus=campus, students__status__in=ROSTER_STATUSES)
        .distinct()
        .order_by(*classroom_order())
        .first()
    )


def _seed_today_attendance(today):
    created_sessions = 0
    created_records = 0
    for campus in Campus.objects.order_by("name"):
        classroom = _first_roster_classroom(campus)
        if classroom is None:
            continue
        session, made = AttendanceSession.objects.get_or_create(
            classroom=classroom,
            date=today,
            defaults={
                "locked_at": timezone.now(),
                "taken_by": classroom.homeroom_teacher,
            },
        )
        if made:
            created_sessions += 1
        elif session.locked_at is None:
            session.locked_at = timezone.now()
            session.taken_by = classroom.homeroom_teacher
            session.save(update_fields=["locked_at", "taken_by"])
        roster = list(
            Student.objects.filter(
                current_classroom=classroom,
                status__in=ROSTER_STATUSES,
            ).order_by("student_code")
        )
        existing = set(
            AttendanceRecord.objects.filter(session=session).values_list(
                "student_id", flat=True
            )
        )
        rows = []
        for index, student in enumerate(roster):
            if student.pk in existing:
                continue
            status = (
                AttendanceRecord.Status.ABSENT
                if index % 7 == 0
                else AttendanceRecord.Status.PRESENT
            )
            rows.append(
                AttendanceRecord(
                    id=uuid4(),
                    session=session,
                    student=student,
                    status=status,
                )
            )
        if rows:
            AttendanceRecord.objects.bulk_create(rows, batch_size=BATCH)
            created_records += len(rows)
    return {"sessions": created_sessions, "records": created_records}


def _seed_uncovered(today):
    from demo.models import Subject
    from demo.service.classroom_seed import classroom_order
    from demo.service.class_service import ensure_subjects

    seed_day = _seed_school_day(today)
    day_map = {
        0: TimetableSlot.Day.MONDAY,
        1: TimetableSlot.Day.TUESDAY,
        2: TimetableSlot.Day.WEDNESDAY,
        3: TimetableSlot.Day.THURSDAY,
        4: TimetableSlot.Day.FRIDAY,
    }
    day = day_map.get(seed_day.weekday())
    if day is None:
        return 0

    locked_teacher_id = None
    locked_classroom = None
    for campus in Campus.objects.order_by("name"):
        classroom = _first_roster_classroom(campus)
        if classroom is None:
            continue
        locked_classroom = classroom
        locked_teacher_id = classroom.homeroom_teacher_id
        break
    if locked_classroom is None:
        return 0

    morning_rooms = list(
        Classroom.objects.filter(session=Classroom.Session.MORNING)
        .exclude(homeroom_teacher__isnull=True)
        .order_by("campus__code", *classroom_order())
    )
    target = None
    seen_locked = False
    for classroom in morning_rooms:
        if classroom.pk == locked_classroom.pk:
            seen_locked = True
            continue
        if not seen_locked:
            continue
        if classroom.homeroom_teacher_id == locked_teacher_id:
            continue
        target = classroom
        break
    if target is None:
        for classroom in morning_rooms:
            if classroom.pk == locked_classroom.pk:
                continue
            if classroom.homeroom_teacher_id == locked_teacher_id:
                continue
            target = classroom
            break
    if target is None or target.homeroom_teacher_id is None:
        return 0

    ensure_subjects()
    math = Subject.objects.filter(code="mathematics").first()
    if math is None:
        return 0
    slot, _made = TimetableSlot.objects.get_or_create(
        classroom=target,
        day_of_week=day,
        period_number=1,
        defaults={
            "subject": math,
            "teacher": target.homeroom_teacher,
            "room_label": target.room_label,
        },
    )
    updates = []
    if slot.teacher_id != target.homeroom_teacher_id:
        slot.teacher = target.homeroom_teacher
        updates.append("teacher")
    if slot.subject_id != math.pk:
        slot.subject = math
        updates.append("subject")
    if updates:
        slot.save(update_fields=updates)
    TeacherAbsence.objects.update_or_create(
        teacher=slot.teacher,
        date=seed_day,
        defaults={"reason": "Seeded uncovered bell for Principal Dashboard"},
    )
    return 1


def _seed_fee_schedules(year):
    created = 0
    for campus in Campus.objects.order_by("name"):
        for division in Division.objects.order_by("sort_order"):
            sessions = DIVISION_SCHEDULE_AMOUNTS.get(
                division.code,
                DIVISION_SCHEDULE_AMOUNTS["elementary"],
            )
            for session, amounts in sessions.items():
                tuition, reg, books, waec, pta, lab, medical = amounts
                _, made = FeeSchedule.objects.get_or_create(
                    academic_year=year,
                    campus=campus,
                    division=division,
                    session=session,
                    defaults={
                        "tuition_lrd": tuition,
                        "registration_id_lrd": reg,
                        "uniform_books_lrd": books,
                        "waec_exam_lrd": waec,
                        "pta_activity_lrd": pta,
                        "lab_ict_lrd": lab,
                        "medical_lrd": medical,
                        "other_fees": [],
                        "is_active": True,
                    },
                )
                if made:
                    created += 1
    return created


def _clearance_status_for_amounts(paid, total, period, config):
    if total <= Decimal("0.00"):
        pct = Decimal("100.00")
    else:
        pct = min(
            Decimal("100.00"),
            ((paid / total) * Decimal("100.00")).quantize(Decimal("0.01")),
        )
    sem1_req = config.sem1_clearance_threshold_pct if config is not None else Decimal("50.00")
    sem2_req = config.sem2_clearance_threshold_pct if config is not None else Decimal("100.00")
    cond_req = config.conditional_clearance_threshold_pct if config is not None else Decimal("25.00")
    semester = period.semester if period is not None else 1
    required = sem2_req if semester >= 2 else sem1_req
    if pct >= required:
        return ExamClearance.Status.CLEARED
    if cond_req > Decimal("0.00") and pct >= cond_req:
        return ExamClearance.Status.CONDITIONAL
    return ExamClearance.Status.HOLD


def _seed_invoices(year, period, fx, today, config=None):
    bursar = User.objects.filter(
        memberships__role=RoleMembership.Role.BUSINESS_MANAGER,
        app_scope=User.AppScope.DEMO,
    ).first()
    students = list(
        Student.objects.filter(status__in=ROSTER_STATUSES)
        .select_related("current_classroom__grade_level")
        .order_by("student_code")
        .only(
            "id",
            "student_code",
            "campus_id",
            "current_classroom__session",
            "current_classroom__grade_level__division_id",
        )
    )
    schedules = {
        (row.campus_id, row.division_id, row.session): row
        for row in FeeSchedule.objects.filter(academic_year=year, is_active=True)
    }
    existing = set(
        StudentInvoice.objects.filter(academic_year=year).values_list(
            "student_id", flat=True
        )
    )
    invoices = []
    receipts = []
    clearances = []
    receipt_seq = PaymentReceipt.objects.count() + 1
    invoice_seq = StudentInvoice.objects.count() + 1
    for index, student in enumerate(students):
        if student.pk in existing:
            continue
        classroom = student.current_classroom
        schedule = None
        if classroom is not None and classroom.grade_level_id is not None:
            schedule = schedules.get(
                (student.campus_id, classroom.grade_level.division_id, classroom.session)
            )
        if schedule is not None:
            itemized, total_lrd = schedule_itemized_dict(schedule)
            session = schedule.session
        else:
            itemized = {"tuition_lrd": str(TUITION_LRD)}
            total_lrd = TUITION_LRD
            session = classroom.session if classroom is not None else "morning"

        bucket = index % 10
        if bucket < 6:
            paid = total_lrd
            status = StudentInvoice.Status.PAID
            balance = Decimal("0")
        elif bucket == 6:
            paid = (total_lrd * Decimal("0.60")).quantize(Decimal("0.01"))
            status = StudentInvoice.Status.PARTIAL
            balance = total_lrd - paid
        elif bucket == 7:
            paid = (total_lrd * Decimal("0.35")).quantize(Decimal("0.01"))
            status = StudentInvoice.Status.PARTIAL
            balance = total_lrd - paid
        else:
            paid = Decimal("0")
            status = StudentInvoice.Status.OPEN
            balance = total_lrd
        invoice = StudentInvoice(
            id=uuid4(),
            invoice_number=f"INV-{year.label.replace('/', '')}-{invoice_seq:05d}",
            student=student,
            academic_year=year,
            fee_schedule=schedule,
            session=session,
            itemized=itemized,
            total_lrd=total_lrd,
            discount_lrd=Decimal("0"),
            paid_lrd=paid,
            balance_lrd=balance,
            status=status,
            fx_rate_snapshot=fx,
        )
        invoices.append(invoice)
        invoice_seq += 1
        if paid > 0:
            method = (
                PaymentReceipt.Method.LONESTAR_MTN_MOMO,
                PaymentReceipt.Method.ORANGE_MONEY,
                PaymentReceipt.Method.BANK_DEPOSIT,
                PaymentReceipt.Method.CASH,
            )[index % 4]
            if bucket < 6:
                paid_at = timezone.make_aware(
                    datetime.combine(today - timedelta(days=index % 5), time(10, 0))
                )
            elif index % 3 == 0:
                paid_at = timezone.make_aware(
                    datetime.combine(today - timedelta(days=20 + (index % 5)), time(11, 0))
                )
            else:
                paid_at = timezone.make_aware(
                    datetime.combine(today - timedelta(days=45 + (index % 10)), time(12, 0))
                )
            receipts.append(
                PaymentReceipt(
                    id=uuid4(),
                    receipt_number=f"RCP-{today.year}-{receipt_seq:05d}",
                    invoice=invoice,
                    method=method,
                    reference_number=f"SEED-{receipt_seq}",
                    tendered_currency=PaymentReceipt.Currency.LRD,
                    tendered_amount=paid,
                    fx_rate_lrd_per_usd=fx,
                    settled_amount_lrd=paid,
                    status=PaymentReceipt.Status.CONFIRMED,
                    recorded_by=bursar,
                    paid_at=paid_at,
                )
            )
            receipt_seq += 1
        if period is not None:
            clearances.append(
                ExamClearance(
                    id=uuid4(),
                    student=student,
                    marking_period=period,
                    status=_clearance_status_for_amounts(paid, total_lrd, period, config),
                )
            )
    StudentInvoice.objects.bulk_create(invoices, batch_size=BATCH)
    PaymentReceipt.objects.bulk_create(receipts, batch_size=BATCH)
    if clearances:
        ExamClearance.objects.bulk_create(clearances, ignore_conflicts=True, batch_size=BATCH)

    voided_created = _seed_voided_receipt(year, fx, today, bursar)
    usd_created = _seed_usd_receipt(year, period, fx, today, bursar, config)
    override_created = _seed_conditional_clearance_override(year, period, bursar)
    return {
        "invoices": len(invoices),
        "receipts": len(receipts) + voided_created + usd_created,
        "clearances": len(clearances) + override_created,
    }


def _seed_voided_receipt(year, fx, today, bursar):
    if PaymentReceipt.objects.filter(reference_number="SEED-VOID-0001").exists():
        return 0
    target_invoice = (
        StudentInvoice.objects.filter(
            academic_year=year,
            status=StudentInvoice.Status.PARTIAL,
        )
        .order_by("invoice_number")
        .first()
    )
    if target_invoice is None:
        return 0
    void_amount = Decimal("15000.00")
    receipt_number = f"RCP-{today.year}-VOID1"
    if PaymentReceipt.objects.filter(receipt_number=receipt_number).exists():
        receipt_number = f"RCP-{today.year}-V{PaymentReceipt.objects.count() + 1:04d}"
    PaymentReceipt.objects.create(
        receipt_number=receipt_number,
        invoice=target_invoice,
        method=PaymentReceipt.Method.LONESTAR_MTN_MOMO,
        reference_number="SEED-VOID-0001",
        tendered_currency=PaymentReceipt.Currency.LRD,
        tendered_amount=void_amount,
        fx_rate_lrd_per_usd=fx,
        settled_amount_lrd=void_amount,
        status=PaymentReceipt.Status.VOIDED,
        notes="Seeded voided duplicate mobile money entry",
        recorded_by=bursar,
        void_reason="Duplicate MoMo reference entered in error",
        voided_by=bursar,
        voided_at=timezone.now() - timedelta(days=1),
        paid_at=timezone.make_aware(datetime.combine(today - timedelta(days=3), time(14, 15))),
    )
    return 1


def _seed_usd_receipt(year, period, fx, today, bursar, config):
    if PaymentReceipt.objects.filter(reference_number="SEED-USD-0001").exists():
        return 0
    target_invoice = (
        StudentInvoice.objects.select_related("student")
        .filter(
            academic_year=year,
            status=StudentInvoice.Status.OPEN,
        )
        .order_by("invoice_number")
        .first()
    )
    if target_invoice is None:
        return 0
    usd_amount = Decimal("250.00")
    settled_lrd = (usd_amount * fx).quantize(Decimal("0.01"))
    net_due = max(Decimal("0.00"), target_invoice.total_lrd - target_invoice.discount_lrd)
    if settled_lrd >= net_due:
        usd_amount = Decimal("100.00")
        settled_lrd = (usd_amount * fx).quantize(Decimal("0.01"))

    receipt_number = f"RCP-{today.year}-USD01"
    if PaymentReceipt.objects.filter(receipt_number=receipt_number).exists():
        receipt_number = f"RCP-{today.year}-U{PaymentReceipt.objects.count() + 1:04d}"
    PaymentReceipt.objects.create(
        receipt_number=receipt_number,
        invoice=target_invoice,
        method=PaymentReceipt.Method.BANK_DEPOSIT,
        bank_name="LBDI Monrovia",
        reference_number="SEED-USD-0001",
        tendered_currency=PaymentReceipt.Currency.USD,
        tendered_amount=usd_amount,
        fx_rate_lrd_per_usd=fx,
        settled_amount_lrd=settled_lrd,
        status=PaymentReceipt.Status.CONFIRMED,
        notes="Seeded USD-tendered tuition installment",
        recorded_by=bursar,
        paid_at=timezone.make_aware(datetime.combine(today - timedelta(days=2), time(9, 30))),
    )
    new_paid = target_invoice.paid_lrd + settled_lrd
    new_balance = max(Decimal("0.00"), net_due - new_paid)
    target_invoice.paid_lrd = new_paid
    target_invoice.balance_lrd = new_balance
    target_invoice.status = (
        StudentInvoice.Status.PAID if new_balance == Decimal("0.00") else StudentInvoice.Status.PARTIAL
    )
    target_invoice.save(update_fields=["paid_lrd", "balance_lrd", "status", "updated_at"])
    if period is not None:
        recalculate_exam_clearance(
            target_invoice.student,
            academic_year=year,
            marking_period=period,
            config=config,
        )
    return 1


def _seed_conditional_clearance_override(year, period, bursar):
    if period is None:
        return 0
    if ExamClearance.objects.filter(
        marking_period=period,
        status=ExamClearance.Status.CONDITIONAL,
    ).exists():
        return 0
    open_invoice = (
        StudentInvoice.objects.select_related("student")
        .filter(academic_year=year, status=StudentInvoice.Status.OPEN)
        .order_by("-invoice_number")
        .first()
    )
    if open_invoice is None:
        return 0
    clearance, _ = ExamClearance.objects.get_or_create(
        student=open_invoice.student,
        marking_period=period,
        defaults={"status": ExamClearance.Status.CONDITIONAL},
    )
    clearance.status = ExamClearance.Status.CONDITIONAL
    clearance.is_manual_override = True
    clearance.override_reason = "Seeded payment plan agreement with Business Manager"
    clearance.override_by = bursar
    clearance.save(
        update_fields=[
            "status",
            "is_manual_override",
            "override_reason",
            "override_by",
            "updated_at",
        ]
    )
    return 1


def _seed_waec(year, pass_threshold):
    grades = GradeLevel.objects.filter(name__in=["Grade 9", "Grade 12"])
    students = list(
        Student.objects.filter(
            status__in=ROSTER_STATUSES,
            current_classroom__grade_level__in=grades,
        )
        .select_related("current_classroom__grade_level")
        .order_by("student_code")
    )
    existing = set(
        WaecCandidate.objects.filter(academic_year=year).values_list("student_id", flat=True)
    )
    rows = []
    for index, student in enumerate(students):
        if student.pk in existing:
            continue
        grade_name = student.current_classroom.grade_level.name
        level = (
            WaecCandidate.ExamLevel.LJHSCE_G9
            if grade_name == "Grade 9"
            else WaecCandidate.ExamLevel.WASSCE_G12
        )
        fee_bucket = index % 5
        if fee_bucket == 0:
            fee = WaecCandidate.FeeStatus.UNPAID
        elif fee_bucket == 1:
            fee = WaecCandidate.FeeStatus.PARTIAL
        else:
            fee = WaecCandidate.FeeStatus.PAID
        docs_ok = index % 6 != 0
        mock = Decimal("62.0") + Decimal(index % 30)
        lab_ok = index % 4 != 0
        candidate = WaecCandidate(
            id=uuid4(),
            student=student,
            academic_year=year,
            exam_level=level,
            candidate_number=f"WAEC-{year.label[:4]}-{index + 1:04d}",
            registered_subjects=["English", "Mathematics"],
            lab_practical_complete=lab_ok,
            mock_avg=mock,
            exam_fee_status=fee,
            documents_complete=docs_ok,
            missing_document_label="" if docs_ok else "Birth certificate",
        )
        apply_readiness(candidate, pass_threshold=pass_threshold)
        rows.append(candidate)
        if not student.is_waec_candidate:
            student.is_waec_candidate = True
    if rows:
        WaecCandidate.objects.bulk_create(rows, batch_size=BATCH)
        Student.objects.filter(pk__in=[row.student_id for row in rows]).update(
            is_waec_candidate=True
        )
    return len(rows)


def _seed_audit():
    actor = User.objects.filter(
        memberships__role=RoleMembership.Role.BUSINESS_MANAGER,
        app_scope=User.AppScope.DEMO,
    ).first()
    principal = User.objects.filter(
        memberships__role=RoleMembership.Role.PRINCIPAL,
        app_scope=User.AppScope.DEMO,
    ).first()
    specs = (
        (
            actor,
            "business_manager",
            "fees",
            "payment_receipt",
            "Recorded tuition payment",
            "Joseph Freeman recorded LRD tuition payment via Lonestar MTN MoMo",
        ),
        (
            principal,
            "principal",
            "attendance",
            "attendance_session",
            "Locked attendance register",
            "Satoru Gojo locked today's attendance register",
        ),
        (
            principal,
            "principal",
            "students",
            "student",
            "Reviewed catchment distribution",
            "Satoru Gojo reviewed Greater Monrovia catchment distribution",
        ),
    )
    created = 0
    from core.models import AuditEvent

    for user, role, module, entity_type, action, headline in specs:
        if AuditEvent.objects.filter(headline=headline, app_scope="demo").exists():
            continue
        write_audit_event(
            actor=user,
            role=role,
            app_scope="demo",
            module=module,
            entity_type=entity_type,
            action=action,
            headline=headline,
        )
        created += 1
    return created
