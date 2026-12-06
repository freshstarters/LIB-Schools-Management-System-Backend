"""Idempotent seed helpers for Library catalog books, circulation loans, and PDF materials."""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.utils import timezone
from django.utils.text import slugify

from core.models import RoleMembership, User
from demo.models import (
    Campus,
    Department,
    GradeLevel,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    StaffProfile,
    Student,
    Subject,
)
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.class_service import ensure_subjects
from demo.service.department_service import ensure_departments

SEED_MATERIAL_PREFIX = "library/materials/seed/"

ECE_GRADES = ("Nursery", "ABC", "K1", "K2")
ELEMENTARY_GRADES = tuple(f"Grade {n}" for n in range(1, 7))
JUNIOR_HIGH_GRADES = tuple(f"Grade {n}" for n in range(7, 10))
SENIOR_HIGH_GRADES = ("Grade 10", "Grade 11", "Grade 12")

ECE_SUBJECT_CODES = ("mathematics", "english-language", "general-science", "social-studies")
ELEMENTARY_SUBJECT_CODES = (
    "mathematics",
    "english-language",
    "general-science",
    "social-studies",
    "computer-science",
)
JUNIOR_SUBJECT_CODES = (
    "mathematics",
    "english-language",
    "general-science",
    "social-studies",
    "liberian-history",
    "literature",
    "french",
    "computer-science",
)
SENIOR_CORE_CODES = ("mathematics", "english-language", "liberian-history", "computer-science")
SENIOR_DEPT_SUBJECTS = {
    "General Science": (
        "physics",
        "chemistry",
        "biology",
        "mathematics",
        "waec-practical-labs",
        "computer-science",
        "english-language",
    ),
    "General Arts": (
        "literature",
        "liberian-history",
        "social-studies",
        "french",
        "economics",
        "english-language",
        "general-science",
    ),
    "Business": (
        "economics",
        "mathematics",
        "english-language",
        "computer-science",
        "social-studies",
        "french",
        "liberian-history",
    ),
    "Technical & Vocational": (
        "physics",
        "mathematics",
        "computer-science",
        "waec-practical-labs",
        "general-science",
        "chemistry",
        "english-language",
    ),
    "Home Economics": (
        "biology",
        "chemistry",
        "general-science",
        "economics",
        "english-language",
        "social-studies",
        "mathematics",
    ),
    "Agriculture": (
        "biology",
        "chemistry",
        "general-science",
        "economics",
        "waec-practical-labs",
        "social-studies",
        "mathematics",
    ),
    "Visual Arts": (
        "literature",
        "liberian-history",
        "social-studies",
        "french",
        "computer-science",
        "english-language",
        "general-science",
    ),
}


def seed_books():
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


def _material_specs(grades, subjects, departments, issuer, teacher_uploader):
    specs = []
    seen_titles = set()

    def add_spec(title, subject_code, grade_name, dept_name, uploader):
        if title in seen_titles:
            return
        subject = subjects.get(subject_code)
        grade = grades.get(grade_name)
        dept = departments.get(dept_name) if dept_name else None
        if subject is None or grade is None:
            return
        if dept_name and dept is None:
            return
        seen_titles.add(title)
        specs.append((title, subject, grade, dept, uploader))

    # Featured Grade 11, Grade 10, and Grade 6 materials (including teacher-uploaded PDF).
    add_spec(
        "Grade 11 Physics Practical Notes",
        "physics",
        "Grade 11",
        "General Science",
        issuer,
    )
    add_spec(
        "Grade 11 General Arts Literature Anthology",
        "literature",
        "Grade 11",
        "General Arts",
        teacher_uploader or issuer,
    )
    add_spec(
        "Grade 10 General Science Physics Lab Guide",
        "physics",
        "Grade 10",
        "General Science",
        issuer,
    )
    add_spec(
        "Grade 10 Core English Essay Guide",
        "english-language",
        "Grade 10",
        None,
        teacher_uploader or issuer,
    )
    add_spec(
        "Grade 6 Mathematics Revision Pack",
        "mathematics",
        "Grade 6",
        None,
        issuer,
    )

    for grade_name in ECE_GRADES:
        for code in ECE_SUBJECT_CODES:
            subj_name = subjects[code].name if code in subjects else code
            for suffix in ("Activity Workbook", "Term Revision Pack"):
                add_spec(f"{grade_name} {subj_name} {suffix}", code, grade_name, None, issuer)

    for grade_name in ELEMENTARY_GRADES:
        for code in ELEMENTARY_SUBJECT_CODES:
            subj_name = subjects[code].name if code in subjects else code
            for suffix in ("Study Guide", "Practice Exercises"):
                uploader = teacher_uploader if (teacher_uploader and suffix == "Practice Exercises") else issuer
                add_spec(f"{grade_name} {subj_name} {suffix}", code, grade_name, None, uploader)

    for grade_name in JUNIOR_HIGH_GRADES:
        for code in JUNIOR_SUBJECT_CODES:
            subj_name = subjects[code].name if code in subjects else code
            for suffix in ("Study Notes", "LJHSCE Prep Pack"):
                uploader = teacher_uploader if (teacher_uploader and suffix == "Study Notes") else issuer
                add_spec(f"{grade_name} {subj_name} {suffix}", code, grade_name, None, uploader)

    for grade_name in SENIOR_HIGH_GRADES:
        for code in SENIOR_CORE_CODES:
            subj_name = subjects[code].name if code in subjects else code
            add_spec(
                f"{grade_name} Core {subj_name} Syllabus Pack",
                code,
                grade_name,
                None,
                issuer,
            )
        for dept_name, subj_codes in SENIOR_DEPT_SUBJECTS.items():
            for code in subj_codes:
                subj_name = subjects[code].name if code in subjects else code
                add_spec(
                    f"{grade_name} {dept_name} {subj_name} Pack",
                    code,
                    grade_name,
                    dept_name,
                    teacher_uploader or issuer,
                )

    return specs


def seed_library_loans_and_materials(today):
    ensure_subjects()
    ensure_departments()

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

    teacher_uploader = (
        User.objects.filter(
            email="grace.johnson@gojo.test",
            app_scope=User.AppScope.DEMO,
        ).first()
        or User.objects.filter(
            memberships__role=RoleMembership.Role.TEACHER,
            app_scope=User.AppScope.DEMO,
        ).first()
    )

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

    grades = {row.name: row for row in GradeLevel.objects.all()}
    subjects = {row.code: row for row in Subject.objects.all()}
    departments = {row.name: row for row in Department.objects.all()}
    specs = _material_specs(grades, subjects, departments, issuer, teacher_uploader)

    existing_titles = set(LibraryMaterial.objects.values_list("title", flat=True))
    media_root = Path(getattr(settings, "MEDIA_ROOT", "media") or "media")
    seed_dir = media_root / "library" / "materials" / "seed"
    seed_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for title, subject, grade, dept, uploader in specs:
        if title in existing_titles:
            continue
        slug = slugify(title) or str(uuid4())
        filename = f"{slug}.pdf"
        rel_key = f"{SEED_MATERIAL_PREFIX}{filename}"
        local_path = seed_dir / filename
        if local_path.is_file():
            file_size = local_path.stat().st_size
        else:
            dept_label = dept.name if dept else "All Departments"
            pdf_bytes = _sample_pdf_bytes(title, f"{subject.name} | {grade.name} | {dept_label}")
            local_path.write_bytes(pdf_bytes)
            file_size = len(pdf_bytes)
        rows.append(
            LibraryMaterial(
                id=uuid4(),
                title=title,
                subject=subject,
                grade_level=grade,
                department=dept,
                pdf_file=rel_key,
                original_filename=filename,
                file_size=file_size,
                uploaded_by=uploader,
            )
        )

    if rows:
        LibraryMaterial.objects.bulk_create(rows, batch_size=200)

    return {"loans": loans_created, "materials": len(rows)}
