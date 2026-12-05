"""Idempotent dashboard domain seed for manual Principal Dashboard testing."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from core.integrations.sms_adapter import sms_sender_id
from core.models import RoleMembership, User
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    AdmissionApplicant,
    Announcement,
    AttendanceRecord,
    AttendanceSession,
    BusRoute,
    BusStop,
    Campus,
    Classroom,
    Department,
    Division,
    ExamClearance,
    FeeSchedule,
    GradeLevel,
    GuardianProfile,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    MarkingPeriod,
    ParentInquiry,
    ParentInquiryReply,
    PaymentReceipt,
    SchoolConfig,
    SmsWallet,
    SmsWalletTransaction,
    StaffProfile,
    Student,
    StudentBusAssignment,
    StudentGuardianLink,
    StudentInvoice,
    Subject,
    TeacherAbsence,
    TimetableSlot,
    WaecCandidate,
)
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.dashboard_service import CATCHMENT_ZONES
from demo.service.finance_service import schedule_itemized_dict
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
        invoices = _seed_invoices(year, period, fx, today)
        waec = _seed_waec(year, config.pass_threshold)
        applicants = _seed_applicants()
        books = _seed_books()
        library_ops = _seed_library_loans_and_materials(today)
        transport = _seed_transport_routes(year)
        communications = _seed_communications()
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


def _seed_invoices(year, period, fx, today):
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
        elif bucket < 8:
            paid = (total_lrd / 2).quantize(Decimal("0.01"))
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
                paid_at = timezone.make_aware(datetime.combine(today - timedelta(days=index % 5), time(10, 0)))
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
                    status=(
                        ExamClearance.Status.CLEARED
                        if balance == 0
                        else ExamClearance.Status.HOLD
                    ),
                )
            )
    StudentInvoice.objects.bulk_create(invoices, batch_size=BATCH)
    PaymentReceipt.objects.bulk_create(receipts, batch_size=BATCH)
    if clearances:
        ExamClearance.objects.bulk_create(clearances, ignore_conflicts=True, batch_size=BATCH)
    return {"invoices": len(invoices), "receipts": len(receipts), "clearances": len(clearances)}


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


def _seed_applicants():
    campus = Campus.objects.order_by("name").first()
    grade = GradeLevel.objects.filter(name="Grade 1").first() or GradeLevel.objects.first()
    if campus is None or grade is None:
        return 0
    specs = (
        ("Musu Kollie", AdmissionApplicant.Stage.INQUIRY),
        ("Joseph Paye", AdmissionApplicant.Stage.APPLICATION),
        ("Faith Toe", AdmissionApplicant.Stage.PLACEMENT_TEST),
        ("Daniel Freeman", AdmissionApplicant.Stage.ACCEPTED),
        ("Helena Johnson", AdmissionApplicant.Stage.ACCEPTED),
    )
    created = 0
    for name, stage in specs:
        _, made = AdmissionApplicant.objects.get_or_create(
            full_name=name,
            target_campus=campus,
            target_grade=grade,
            defaults={
                "date_of_birth": timezone.localdate().replace(year=2015),
                "gender": AdmissionApplicant.Gender.FEMALE
                if "a" in name.lower()
                else AdmissionApplicant.Gender.MALE,
                "guardian_name": f"Parent of {name.split()[0]}",
                "guardian_phone": "+231770000001",
                "stage": stage,
                "previous_school": "Community School",
            },
        )
        if made:
            created += 1
    return created


def _seed_books():
    campuses = list(Campus.objects.order_by("name"))
    if not campuses:
        return 0
    specs = (
        ("ENG-01", "Liberian English Reader", "Ministry of Education"),
        ("MATH-01", "Junior High Mathematics", "WAEC Prep"),
        ("SCI-01", "Integrated Science", "Science Desk"),
        ("HIST-01", "History of Liberia", "Social Studies"),
        ("LIT-01", "West African Literature", "English Dept"),
        ("GEO-01", "Geography of West Africa", "Social Studies"),
    )
    created = 0
    for campus in campuses:
        for code, title, author in specs:
            _, made = LibraryBook.objects.get_or_create(
                campus=campus,
                code=code,
                defaults={
                    "title": title,
                    "author": author,
                    "subject": author,
                    "total_copies": 12,
                    "available_copies": 10,
                    "shelf_location": "A1",
                },
            )
            if made:
                created += 1
    return created


def _sample_pdf_bytes(title, subtitle):
    safe_title = title.replace("(", "[").replace(")", "]")
    safe_sub = subtitle.replace("(", "[").replace(")", "]")
    stream = (
        f"BT /F1 18 Tf 72 720 Td ({safe_title}) Tj "
        f"0 -28 Td /F1 12 Tf ({safe_sub}) Tj ET"
    ).encode("latin-1", errors="replace")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
        ),
        (
            f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def _seed_library_loans_and_materials(today):
    librarian = User.objects.filter(
        email="martha.williams@gojo.test",
        app_scope=User.AppScope.DEMO,
    ).first()
    if librarian is not None:
        profile = StaffProfile.objects.filter(user=librarian).first()
        if profile is not None and profile.job_title != "Librarian":
            profile.job_title = "Librarian"
            profile.save(update_fields=["job_title", "updated_at"])

    issuer = (
        librarian
        or User.objects.filter(
            memberships__role=RoleMembership.Role.PRINCIPAL,
            app_scope=User.AppScope.DEMO,
        ).first()
    )
    if issuer is None:
        return {"loans": 0, "materials": 0}

    loans_created = 0
    satta = Student.objects.select_related("campus").filter(student_code__endswith="-0000").first()
    paynesville = Campus.objects.filter(code="paynesville").first()
    sinkor = Campus.objects.filter(code="sinkor").first()

    if satta is not None and paynesville is not None:
        sci_book = LibraryBook.objects.filter(campus=satta.campus, code="SCI-01").first()
        eng_book = LibraryBook.objects.filter(campus=satta.campus, code="ENG-01").first()
        if sci_book is not None and not LibraryLoan.objects.filter(
            book=sci_book,
            borrower_student=satta,
            status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE),
        ).exists():
            LibraryLoan.objects.create(
                book=sci_book,
                borrower_student=satta,
                issued_by=issuer,
                issued_at=timezone.now() - timedelta(days=4),
                due_date=today + timedelta(days=10),
                status=LibraryLoan.Status.ISSUED,
                notes="Seeded semester science textbook loan",
            )
            if sci_book.available_copies > 0:
                sci_book.available_copies -= 1
                sci_book.save(update_fields=["available_copies", "updated_at"])
            loans_created += 1

        if eng_book is not None and not LibraryLoan.objects.filter(
            book=eng_book,
            borrower_student=satta,
            status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE),
        ).exists():
            LibraryLoan.objects.create(
                book=eng_book,
                borrower_student=satta,
                issued_by=issuer,
                issued_at=timezone.now() - timedelta(days=21),
                due_date=today - timedelta(days=5),
                status=LibraryLoan.Status.OVERDUE,
                notes="Seeded overdue textbook return reminder",
            )
            if eng_book.available_copies > 0:
                eng_book.available_copies -= 1
                eng_book.save(update_fields=["available_copies", "updated_at"])
            loans_created += 1

    if sinkor is not None:
        sinkor_student = (
            Student.objects.filter(campus=sinkor, status__in=ROSTER_STATUSES)
            .order_by("student_code")
            .first()
        )
        math_book = LibraryBook.objects.filter(campus=sinkor, code="MATH-01").first()
        if (
            sinkor_student is not None
            and math_book is not None
            and not LibraryLoan.objects.filter(
                book=math_book,
                borrower_student=sinkor_student,
            ).exists()
        ):
            LibraryLoan.objects.create(
                book=math_book,
                borrower_student=sinkor_student,
                issued_by=issuer,
                issued_at=timezone.now() - timedelta(days=2),
                due_date=today + timedelta(days=12),
                status=LibraryLoan.Status.ISSUED,
            )
            if math_book.available_copies > 0:
                math_book.available_copies -= 1
                math_book.save(update_fields=["available_copies", "updated_at"])
            loans_created += 1

    materials_created = 0
    grade_10 = GradeLevel.objects.filter(name="Grade 10").first()
    grade_6 = GradeLevel.objects.filter(name="Grade 6").first()
    sci_dept = Department.objects.filter(name="General Science").first()
    math_subject = Subject.objects.filter(code="mathematics").first()
    eng_subject = Subject.objects.filter(code="english-language").first()
    phys_subject = Subject.objects.filter(code="physics").first()

    material_specs = []
    if phys_subject and grade_10 and sci_dept:
        material_specs.append(
            (
                "Grade 10 General Science Physics Lab Guide",
                phys_subject,
                grade_10,
                sci_dept,
                "grade10-physics-lab-guide.pdf",
            )
        )
    if eng_subject and grade_10:
        material_specs.append(
            (
                "Grade 10 Core English Essay Guide",
                eng_subject,
                grade_10,
                None,
                "grade10-core-english-guide.pdf",
            )
        )
    if math_subject and grade_6:
        material_specs.append(
            (
                "Grade 6 Mathematics Revision Pack",
                math_subject,
                grade_6,
                None,
                "grade6-mathematics-revision.pdf",
            )
        )
    if (
        satta is not None
        and satta.current_classroom is not None
        and phys_subject is not None
        and satta.current_classroom.grade_level_id != (grade_10.pk if grade_10 else None)
    ):
        satta_grade = satta.current_classroom.grade_level
        satta_dept = satta.current_classroom.department
        material_specs.append(
            (
                f"{satta_grade.name} Physics Practical Notes",
                phys_subject,
                satta_grade,
                satta_dept,
                f"{satta_grade.name.lower().replace(' ', '')}-physics-notes.pdf",
            )
        )

    for title, subject, grade, dept, filename in material_specs:
        if LibraryMaterial.objects.filter(title=title).exists():
            continue
        dept_label = dept.name if dept else "All Departments"
        pdf_bytes = _sample_pdf_bytes(title, f"{subject.name} | {grade.name} | {dept_label}")
        LibraryMaterial.objects.create(
            title=title,
            subject=subject,
            grade_level=grade,
            department=dept,
            pdf_file=ContentFile(pdf_bytes, name=filename),
            original_filename=filename,
            file_size=len(pdf_bytes),
            uploaded_by=issuer,
        )
        materials_created += 1

    return {"loans": loans_created, "materials": materials_created}


def _seed_transport_routes(year):
    campuses = {c.name.lower(): c for c in Campus.objects.all()}
    sinkor = next((c for name, c in campuses.items() if "sinkor" in name), None)
    paynesville = next((c for name, c in campuses.items() if "paynesville" in name), None)
    if sinkor is None:
        sinkor = Campus.objects.order_by("name").first()
    if sinkor is None:
        return {"routes": 0, "assignments": 0}

    specs = [
        (
            sinkor,
            "RTE-SK-01",
            "Sinkor–Tubman Blvd Express",
            "LBR-BUS-104",
            32,
            "Moses Kollie",
            "+231770412301",
            "Comfort Toe",
            "+231886412302",
            [
                ("ELWA Junction", time(6, 45), time(15, 45)),
                ("Airfield Shortcut", time(7, 0), time(15, 30)),
                ("Sinkor 12th Street", time(7, 15), time(15, 15)),
                ("Gojo Sinkor Campus", time(7, 30), time(15, 0)),
            ],
        ),
    ]
    if paynesville is not None and paynesville.pk != sinkor.pk:
        specs.append(
            (
                paynesville,
                "RTE-PV-01",
                "Paynesville–Red Light Shuttle",
                "LBR-BUS-208",
                28,
                "Samuel Flomo",
                "+231770523401",
                "Grace Tarnue",
                "+231886523402",
                [
                    ("Red Light Market", time(6, 40), time(15, 50)),
                    ("Duport Road Junction", time(6, 55), time(15, 35)),
                    ("SKD Boulevard", time(7, 10), time(15, 20)),
                    ("Gojo Paynesville Campus", time(7, 25), time(15, 0)),
                ],
            )
        )

    routes_created = 0
    assignments_created = 0
    routes_by_campus = {}
    for (
        campus,
        code,
        name,
        plate,
        capacity,
        driver_name,
        driver_phone,
        conductor_name,
        conductor_phone,
        stop_specs,
    ) in specs:
        route, made = BusRoute.objects.get_or_create(
            campus=campus,
            code=code,
            defaults={
                "name": name,
                "vehicle_plate": plate,
                "seat_capacity": capacity,
                "driver_name": driver_name,
                "driver_phone": driver_phone,
                "conductor_name": conductor_name,
                "conductor_phone": conductor_phone,
                "is_active": True,
            },
        )
        if made:
            routes_created += 1
        stops = []
        for idx, (stop_name, pickup_t, dropoff_t) in enumerate(stop_specs, start=1):
            stop, _ = BusStop.objects.get_or_create(
                route=route,
                order=idx,
                defaults={
                    "stop_name": stop_name,
                    "pickup_time": pickup_t,
                    "dropoff_time": dropoff_t,
                },
            )
            stops.append(stop)
        routes_by_campus[campus.pk] = (route, stops)

    # Prioritize portal-linked students so Student and Parent portals immediately show assignments.
    priority_ids = set(
        StudentGuardianLink.objects.filter(guardian__user__isnull=False).values_list(
            "student_id", flat=True
        )
    )
    priority_ids.update(
        Student.objects.filter(user__isnull=False).values_list("id", flat=True)
    )

    for campus_id, (route, stops) in routes_by_campus.items():
        boarding_stops = stops[:-1] or stops
        campus_students = list(
            Student.objects.filter(campus_id=campus_id, status__in=ROSTER_STATUSES)
            .order_by("student_code")
        )
        ordered = sorted(
            campus_students,
            key=lambda s: (0 if s.pk in priority_ids else 1, s.student_code),
        )[:4]
        for idx, student in enumerate(ordered):
            if StudentBusAssignment.objects.filter(
                student=student, academic_year=year
            ).exists():
                continue
            stop = boarding_stops[idx % len(boarding_stops)]
            StudentBusAssignment.objects.create(
                student=student,
                route=route,
                stop=stop,
                academic_year=year,
            )
            assignments_created += 1

    return {"routes": routes_created, "assignments": assignments_created}


def _seed_audit():
    if write_audit_event.__module__:
        pass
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


def _seed_communications():
    principal = User.objects.filter(
        memberships__role=RoleMembership.Role.PRINCIPAL,
        app_scope=User.AppScope.DEMO,
    ).first()
    bursar = User.objects.filter(
        memberships__role=RoleMembership.Role.BUSINESS_MANAGER,
        app_scope=User.AppScope.DEMO,
    ).first()

    wallet, wallet_created = SmsWallet.objects.get_or_create(
        singleton=True,
        defaults={
            "balance_lrd": Decimal("28450.00"),
            "unit_cost_lrd": Decimal("15.00"),
            "sender_id": sms_sender_id(),
        },
    )
    if wallet_created:
        SmsWalletTransaction.objects.create(
            wallet=wallet,
            transaction_type=SmsWalletTransaction.TransactionType.TOPUP,
            amount_lrd=Decimal("28450.00"),
            balance_after_lrd=Decimal("28450.00"),
            payment_method=SmsWalletTransaction.PaymentMethod.LONESTAR_MTN_MOMO,
            reference="MOMO-SEED-28450",
            note="Opening Gojo Institute Parent SMS Wallet balance",
            created_by=bursar or principal,
        )

    announcements_created = 0
    if not Announcement.objects.exists():
        now = timezone.now()
        senior_high = Division.objects.filter(code="senior-high").first()
        sinkor = Campus.objects.filter(code="sinkor").first()
        specs = [
            {
                "title": "Period 2 Report Card Issuance & PTA Forum",
                "body": (
                    "Dear Parents, Period 2 report cards will be distributed this Friday "
                    "from 9:00 AM to 1:00 PM at the Sinkor campus auditorium."
                ),
                "audience_type": Announcement.AudienceType.PARENTS_ONLY,
                "channels": [Announcement.Channel.IN_APP, Announcement.Channel.EMAIL, Announcement.Channel.SMS],
                "status": Announcement.Status.PUBLISHED,
                "published_at": now - timedelta(days=2),
            },
            {
                "title": "Grade 9 & 12 WAEC Registration Clearance Deadline",
                "body": (
                    "All WAEC and WASSCE candidates must settle exam registration fees "
                    "with the Business Manager desk before Friday afternoon."
                ),
                "audience_type": Announcement.AudienceType.WAEC_CANDIDATES,
                "channels": [Announcement.Channel.IN_APP, Announcement.Channel.SMS],
                "status": Announcement.Status.DRAFT,
                "published_at": None,
            },
            {
                "title": "Senior High Mid-Term Science Lab Schedule",
                "body": (
                    "Senior High science practicals run Monday through Wednesday after "
                    "fourth period in the Sinkor laboratory."
                ),
                "audience_type": Announcement.AudienceType.DIVISION if senior_high else Announcement.AudienceType.ALL_CAMPUS,
                "target_division": senior_high,
                "channels": [Announcement.Channel.IN_APP],
                "status": Announcement.Status.PUBLISHED,
                "published_at": now - timedelta(days=5),
            },
            {
                "title": "Sinkor Campus Saturday Gate Maintenance",
                "body": (
                    "Main Tubman Blvd gate maintenance begins Saturday at 8:00 AM. "
                    "Weekend study hall students should enter through the annex gate."
                ),
                "audience_type": Announcement.AudienceType.CAMPUS if sinkor else Announcement.AudienceType.ALL_CAMPUS,
                "target_campus": sinkor,
                "channels": [Announcement.Channel.IN_APP, Announcement.Channel.EMAIL],
                "status": Announcement.Status.SCHEDULED,
                "scheduled_for": now + timedelta(days=3),
                "published_at": None,
            },
        ]
        for spec in specs:
            Announcement.objects.create(
                **spec,
                created_by=principal,
                published_by=principal if spec["status"] == Announcement.Status.PUBLISHED else None,
            )
            announcements_created += 1

    inquiries_created = 0
    if not ParentInquiry.objects.exists():
        guardians = list(GuardianProfile.objects.order_by("full_name")[:3])
        for idx, guardian in enumerate(guardians):
            link = StudentGuardianLink.objects.filter(guardian=guardian).select_related("student").first()
            student = link.student if link else None
            if idx == 0:
                ParentInquiry.objects.create(
                    guardian=guardian,
                    student=student,
                    category=ParentInquiry.Category.BILLING,
                    subject="Period 2 Tuition Receipt Confirmation",
                    body="Good morning, I paid via Lonestar MTN MoMo yesterday and want to confirm exam clearance is updated.",
                    status=ParentInquiry.Status.OPEN,
                    is_unread_by_staff=True,
                )
            elif idx == 1:
                ParentInquiry.objects.create(
                    guardian=guardian,
                    student=student,
                    category=ParentInquiry.Category.TRANSPORT,
                    subject="Sinkor Bus Route Morning Pickup Time",
                    body="Could you confirm the Congo Town junction pickup window for next week?",
                    status=ParentInquiry.Status.OPEN,
                    is_unread_by_staff=True,
                )
            else:
                inq = ParentInquiry.objects.create(
                    guardian=guardian,
                    student=student,
                    category=ParentInquiry.Category.ACADEMICS,
                    subject="WAEC Mock Exam Study Guide",
                    body="Will Grade 12 candidates receive printed past-paper booklets before mock week?",
                    status=ParentInquiry.Status.IN_PROGRESS,
                    is_unread_by_staff=False,
                )
                ParentInquiryReply.objects.create(
                    inquiry=inq,
                    author=principal,
                    author_role="principal",
                    body="Yes, PDF past-paper packs are already posted in Library & Books and printed copies will be issued Monday.",
                )
            inquiries_created += 1

    return {
        "wallet_created": wallet_created,
        "announcements": announcements_created,
        "inquiries": inquiries_created,
    }
