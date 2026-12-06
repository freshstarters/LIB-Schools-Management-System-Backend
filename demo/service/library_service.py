"""Library & Textbooks catalog, transactional circulation, overdue tracking, and PDF materials."""

from datetime import timedelta
import os
from pathlib import Path
from uuid import UUID

from django.conf import settings

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    SUPPORT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.service.audit_service import write_audit_event
from demo.models import (
    Campus,
    ClassSubjectAssignment,
    Department,
    GradeLevel,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    StaffProfile,
    Student,
    StudentGuardianLink,
    Subject,
    TimetableSlot,
)
from demo.service.class_service import SENIOR_HIGH
from demo.service.timetable_service import classrooms_for_actor, monrovia_today

WRITE_ROLES = frozenset({PRINCIPAL, SUPPORT})
STAFF_READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        SUPPORT,
    }
)
READ_ROLES = STAFF_READ_ROLES | frozenset({PARENT, STUDENT})
UPLOAD_ROLES = frozenset({PRINCIPAL, SUPPORT, TEACHER})

DEFAULT_LOAN_DAYS = 14
MAX_PDF_BYTES = 20 * 1024 * 1024  # 20 MB

LOAN_STATUS_LABEL = dict(LibraryLoan.Status.choices)


def _roles(memberships):
    return {row.role for row in memberships}


def _actor_role(memberships, preferred=()):
    held = _roles(memberships)
    for role in preferred:
        if role in held:
            return role
    for role in (
        PRINCIPAL,
        SUPPORT,
        TEACHER,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        PARENT,
        STUDENT,
    ):
        if role in held:
            return role
    return ""


def _actor_name(actor):
    if actor is None:
        return "System"
    return (getattr(actor, "display_name", None) or getattr(actor, "email", "") or "Staff").strip()


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _campus_ids_for(memberships, allowed_roles):
    if any(row.campus_id is None and row.role in allowed_roles for row in memberships):
        return None
    campus_ids = [
        row.campus_id
        for row in memberships
        if row.role in allowed_roles and row.campus_id is not None
    ]
    return campus_ids or None


def _assert_read(memberships):
    if not _roles(memberships).intersection(READ_ROLES):
        raise PermissionDenied()


def _assert_write(memberships, campus_id=None):
    roles = _roles(memberships)
    if not roles.intersection(WRITE_ROLES):
        raise PermissionDenied()
    if campus_id is not None:
        allowed_campuses = _campus_ids_for(memberships, WRITE_ROLES)
        if allowed_campuses is not None and campus_id not in allowed_campuses:
            raise PermissionDenied()


def _student_for_user(actor):
    if actor is None:
        return None
    return (
        Student.objects.select_related(
            "campus",
            "current_classroom__grade_level",
            "current_classroom__department",
        )
        .filter(user_id=actor.pk)
        .first()
    )


def _linked_students_for_parent(actor):
    if actor is None:
        return []
    student_ids = list(
        StudentGuardianLink.objects.filter(guardian__user_id=actor.pk).values_list(
            "student_id", flat=True
        )
    )
    if not student_ids:
        return []
    return list(
        Student.objects.select_related(
            "campus",
            "current_classroom__grade_level",
            "current_classroom__department",
        ).filter(pk__in=student_ids)
    )


def sync_overdue_loans(today=None):
    """Transition any open ISSUED loan past its due date to OVERDUE."""
    cutoff = today or monrovia_today()
    return LibraryLoan.objects.filter(
        status=LibraryLoan.Status.ISSUED,
        returned_at__isnull=True,
        due_date__lt=cutoff,
    ).update(status=LibraryLoan.Status.OVERDUE, updated_at=timezone.now())


def _visible_books_queryset(memberships, actor):
    roles = _roles(memberships)
    query = LibraryBook.objects.select_related("campus", "grade_level")
    if roles.intersection(STAFF_READ_ROLES):
        campus_ids = _campus_ids_for(memberships, STAFF_READ_ROLES)
        if campus_ids is not None:
            query = query.filter(campus_id__in=campus_ids)
        return query
    if PARENT in roles:
        children = _linked_students_for_parent(actor)
        campus_ids = [c.campus_id for c in children if c.campus_id]
        if campus_ids:
            return query.filter(campus_id__in=campus_ids)
        return query
    if STUDENT in roles:
        student = _student_for_user(actor)
        if student is not None and student.campus_id:
            return query.filter(campus_id=student.campus_id)
        return query
    return LibraryBook.objects.none()


def _visible_loans_queryset(memberships, actor):
    roles = _roles(memberships)
    query = LibraryLoan.objects.select_related(
        "book__campus",
        "book__grade_level",
        "borrower_student__campus",
        "borrower_student__current_classroom__grade_level",
        "borrower_student__current_classroom__department",
        "borrower_staff__campus",
        "issued_by",
    )
    office_readers = frozenset(
        {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS, SUPPORT}
    )
    if roles.intersection(office_readers):
        campus_ids = _campus_ids_for(memberships, office_readers)
        if campus_ids is not None:
            query = query.filter(book__campus_id__in=campus_ids)
        return query
    if TEACHER in roles:
        allowed_classrooms = classrooms_for_actor(memberships)
        return query.filter(
            Q(borrower_student__current_classroom__in=allowed_classrooms)
            | Q(borrower_staff__user_id=actor.pk)
        )
    if PARENT in roles:
        children = _linked_students_for_parent(actor)
        return query.filter(borrower_student_id__in=[c.pk for c in children])
    if STUDENT in roles:
        student = _student_for_user(actor)
        if student is None:
            return LibraryLoan.objects.none()
        return query.filter(borrower_student_id=student.pk)
    return LibraryLoan.objects.none()


def book_payload(book, *, overdue_count=None):
    issued = max(0, int(book.total_copies) - int(book.available_copies))
    return {
        "id": str(book.pk),
        "campus_id": str(book.campus_id),
        "campus_name": book.campus.name if book.campus_id else "",
        "code": book.code,
        "title": book.title,
        "author": book.author,
        "subject": book.subject,
        "grade_level_id": str(book.grade_level_id) if book.grade_level_id else None,
        "grade_level_name": book.grade_level.name if book.grade_level_id else None,
        "total_copies": int(book.total_copies),
        "available_copies": int(book.available_copies),
        "issued_copies": issued,
        "overdue_copies": int(overdue_count or 0),
        "shelf_location": book.shelf_location,
        "updated_at": book.updated_at.isoformat(),
    }


def loan_payload(loan, *, borrower_other_overdue_count=None):
    is_student = loan.borrower_student_id is not None
    if is_student:
        student = loan.borrower_student
        borrower_type = "student"
        borrower_id = str(student.pk)
        borrower_name = student.full_name
        borrower_code = student.student_code
        borrower_detail = (
            student.current_classroom.display_name
            if student.current_classroom_id
            else student.campus.name
        )
    else:
        staff = loan.borrower_staff
        borrower_type = "staff"
        borrower_id = str(staff.pk)
        borrower_name = staff.full_name
        borrower_code = staff.staff_code
        borrower_detail = staff.job_title or staff.get_role_display()

    today = monrovia_today()
    days_overdue = 0
    if loan.status != LibraryLoan.Status.RETURNED and loan.due_date < today:
        days_overdue = (today - loan.due_date).days

    payload = {
        "id": str(loan.pk),
        "book_id": str(loan.book_id),
        "book_code": loan.book.code,
        "book_title": loan.book.title,
        "book_author": loan.book.author,
        "campus_id": str(loan.book.campus_id),
        "campus_name": loan.book.campus.name,
        "borrower_type": borrower_type,
        "borrower_id": borrower_id,
        "borrower_name": borrower_name,
        "borrower_code": borrower_code,
        "borrower_detail": borrower_detail,
        "issued_by_id": str(loan.issued_by_id),
        "issued_by_name": _actor_name(loan.issued_by),
        "issued_at": loan.issued_at.isoformat(),
        "due_date": loan.due_date.isoformat(),
        "returned_at": loan.returned_at.isoformat() if loan.returned_at else None,
        "status": loan.status,
        "status_label": LOAN_STATUS_LABEL.get(loan.status, loan.status),
        "days_overdue": days_overdue,
        "notes": loan.notes,
        "updated_at": loan.updated_at.isoformat(),
    }
    if borrower_other_overdue_count is not None:
        payload["borrower_other_overdue_count"] = int(borrower_other_overdue_count)
    return payload


def material_payload(material):
    return {
        "id": str(material.pk),
        "title": material.title,
        "subject_id": str(material.subject_id),
        "subject_name": material.subject.name,
        "subject_code": material.subject.code,
        "grade_level_id": str(material.grade_level_id),
        "grade_level_name": material.grade_level.name,
        "department_id": str(material.department_id) if material.department_id else None,
        "department_name": material.department.name if material.department_id else None,
        "original_filename": material.original_filename or os.path.basename(material.pdf_file.name),
        "file_size": int(material.file_size or 0),
        "uploaded_by_id": str(material.uploaded_by_id),
        "uploaded_by_name": _actor_name(material.uploaded_by),
        "created_at": material.created_at.isoformat(),
        "updated_at": material.updated_at.isoformat(),
    }


def list_books_queryset(params, memberships, actor):
    _assert_read(memberships)
    sync_overdue_loans()
    query = _visible_books_queryset(memberships, actor)

    search = str(params.get("search") or params.get("q") or "").strip()
    if search:
        query = query.filter(
            Q(code__icontains=search)
            | Q(title__icontains=search)
            | Q(author__icontains=search)
            | Q(subject__icontains=search)
            | Q(shelf_location__icontains=search)
        )
    campus = str(params.get("campus") or "").strip()
    if campus:
        query = query.filter(campus_id=_parse_uuid(campus, "campus"))
    grade_level = str(params.get("grade_level") or "").strip()
    if grade_level:
        query = query.filter(grade_level_id=_parse_uuid(grade_level, "grade_level"))
    availability = str(params.get("availability") or "").strip().lower()
    if availability == "available":
        query = query.filter(available_copies__gt=0)
    elif availability == "out_of_stock":
        query = query.filter(available_copies=0)

    return query.annotate(
        overdue_count=Count(
            "loans",
            filter=Q(loans__status=LibraryLoan.Status.OVERDUE),
        )
    )


def books_summary(memberships, actor):
    base_books = _visible_books_queryset(memberships, actor)
    totals = base_books.aggregate(
        total_titles=Count("id"),
        total_copies=Count("id"),  # placeholder overwritten below
    )
    from django.db.models import Sum
    from django.db.models.functions import Coalesce

    sums = base_books.aggregate(
        total_copies=Coalesce(Sum("total_copies"), 0),
        available_copies=Coalesce(Sum("available_copies"), 0),
    )
    total_copies = int(sums["total_copies"])
    available_copies = int(sums["available_copies"])
    overdue_loans = _visible_loans_queryset(memberships, actor).filter(
        status=LibraryLoan.Status.OVERDUE
    ).count()
    total_materials = _visible_materials_queryset(memberships, actor).count()
    return {
        "total_titles": int(totals["total_titles"]),
        "total_copies": total_copies,
        "available_copies": available_copies,
        "issued_copies": max(0, total_copies - available_copies),
        "overdue_loans": overdue_loans,
        "total_materials": total_materials,
    }


def get_book(book_id, memberships, actor):
    _assert_read(memberships)
    sync_overdue_loans()
    book = (
        _visible_books_queryset(memberships, actor)
        .annotate(
            overdue_count=Count(
                "loans",
                filter=Q(loans__status=LibraryLoan.Status.OVERDUE),
            )
        )
        .filter(pk=book_id)
        .first()
    )
    if book is None:
        raise NotFound("Library book was not found.")
    return book_payload(book, overdue_count=book.overdue_count)


def create_book(payload, memberships, actor):
    campus = _resolve_campus(payload.get("campus_id") or payload.get("campus"))
    _assert_write(memberships, campus.pk)

    code = _required_text(payload.get("code"), "code", max_len=64)
    title = _required_text(payload.get("title"), "title", max_len=200)
    author = _optional_text(payload.get("author"), "author", max_len=160)
    subject = _optional_text(payload.get("subject"), "subject", max_len=120)
    shelf_location = _optional_text(payload.get("shelf_location"), "shelf_location", max_len=64)
    grade_level = _optional_grade_level(payload.get("grade_level_id") or payload.get("grade_level"))
    total_copies = _positive_int(payload.get("total_copies"), "total_copies", minimum=1)

    if payload.get("available_copies") in (None, ""):
        available_copies = total_copies
    else:
        available_copies = _positive_int(payload.get("available_copies"), "available_copies", minimum=0)
    if available_copies > total_copies:
        _invalid("available_copies", "Available copies cannot exceed total copies.")

    if LibraryBook.objects.filter(campus=campus, code__iexact=code).exists():
        _invalid("code", "A book with this ISBN/code already exists on this campus.")

    with transaction.atomic():
        try:
            book = LibraryBook.objects.create(
                campus=campus,
                code=code,
                title=title,
                author=author,
                subject=subject,
                grade_level=grade_level,
                total_copies=total_copies,
                available_copies=available_copies,
                shelf_location=shelf_location,
            )
        except IntegrityError:
            _invalid("code", "A book with this ISBN/code already exists on this campus.")
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, WRITE_ROLES),
            campus_id=campus.pk,
            app_scope="demo",
            module="library",
            entity_type="library_book",
            entity_id=book.pk,
            action="created",
            after_json={"code": book.code, "title": book.title, "total_copies": book.total_copies},
            headline=f"{_actor_name(actor)} added {book.title} ({book.code}) to the library catalog",
        )
    book = LibraryBook.objects.select_related("campus", "grade_level").get(pk=book.pk)
    return book_payload(book, overdue_count=0)


def update_book(book_id, payload, memberships, actor):
    _assert_write(memberships)
    with transaction.atomic():
        book = (
            LibraryBook.objects.select_for_update()
            .filter(pk=book_id)
            .first()
        )
        if book is None:
            raise NotFound("Library book was not found.")
        _assert_write(memberships, book.campus_id)

        if "campus_id" in payload or "campus" in payload:
            campus = _resolve_campus(payload.get("campus_id") if "campus_id" in payload else payload.get("campus"))
            if campus.pk != book.campus_id:
                _assert_write(memberships, campus.pk)
                if book.loans.exists():
                    _invalid("campus_id", "Books with loan records cannot move to another campus.")
                book.campus = campus

        if "code" in payload:
            code = _required_text(payload.get("code"), "code", max_len=64)
            clash = (
                LibraryBook.objects.filter(campus=book.campus, code__iexact=code)
                .exclude(pk=book.pk)
                .exists()
            )
            if clash:
                _invalid("code", "A book with this ISBN/code already exists on this campus.")
            book.code = code

        if "title" in payload:
            book.title = _required_text(payload.get("title"), "title", max_len=200)
        if "author" in payload:
            book.author = _optional_text(payload.get("author"), "author", max_len=160)
        if "subject" in payload:
            book.subject = _optional_text(payload.get("subject"), "subject", max_len=120)
        if "shelf_location" in payload:
            book.shelf_location = _optional_text(
                payload.get("shelf_location"), "shelf_location", max_len=64
            )
        if "grade_level_id" in payload or "grade_level" in payload:
            raw_grade = (
                payload.get("grade_level_id")
                if "grade_level_id" in payload
                else payload.get("grade_level")
            )
            book.grade_level = _optional_grade_level(raw_grade)

        active_loans = LibraryLoan.objects.filter(
            book=book,
            status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE),
        ).count()
        old_total = int(book.total_copies)
        new_total = old_total
        if "total_copies" in payload:
            new_total = _positive_int(payload.get("total_copies"), "total_copies", minimum=1)
            if new_total < active_loans:
                _invalid(
                    "total_copies",
                    f"Total copies cannot be less than {active_loans} currently issued copies.",
                )
            book.total_copies = new_total

        if "available_copies" in payload and payload.get("available_copies") not in (None, ""):
            new_available = _positive_int(
                payload.get("available_copies"), "available_copies", minimum=0
            )
            max_available = new_total - active_loans
            if new_available > max_available:
                _invalid(
                    "available_copies",
                    f"Available copies cannot exceed {max_available} given {active_loans} active loans.",
                )
            book.available_copies = new_available
        elif "total_copies" in payload:
            delta = new_total - old_total
            adjusted = int(book.available_copies) + delta
            if adjusted < 0:
                _invalid(
                    "total_copies",
                    "Cannot reduce total copies below currently checked-out copies.",
                )
            book.available_copies = min(new_total, adjusted)

        book.save()
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, WRITE_ROLES),
            campus_id=book.campus_id,
            app_scope="demo",
            module="library",
            entity_type="library_book",
            entity_id=book.pk,
            action="updated",
            after_json={
                "code": book.code,
                "title": book.title,
                "total_copies": book.total_copies,
                "available_copies": book.available_copies,
            },
            headline=f"{_actor_name(actor)} updated {book.title} ({book.code})",
        )
    return get_book(book.pk, memberships, actor)


def delete_book(book_id, memberships, actor):
    _assert_write(memberships)
    with transaction.atomic():
        book = (
            LibraryBook.objects.select_for_update()
            .filter(pk=book_id)
            .first()
        )
        if book is None:
            raise NotFound("Library book was not found.")
        _assert_write(memberships, book.campus_id)
        if book.loans.exists():
            raise EnvelopeError(
                400,
                "book_has_loans",
                "Books with circulation loan history cannot be deleted.",
            )
        title = book.title
        code = book.code
        campus_id = book.campus_id
        book.delete()
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, WRITE_ROLES),
            campus_id=campus_id,
            app_scope="demo",
            module="library",
            entity_type="library_book",
            entity_id=book_id,
            action="deleted",
            headline=f"{_actor_name(actor)} removed {title} ({code}) from the library catalog",
        )


def list_loans_queryset(params, memberships, actor):
    _assert_read(memberships)
    sync_overdue_loans()
    query = _visible_loans_queryset(memberships, actor)

    search = str(params.get("search") or params.get("q") or "").strip()
    if search:
        query = query.filter(
            Q(book__title__icontains=search)
            | Q(book__code__icontains=search)
            | Q(borrower_student__full_name__icontains=search)
            | Q(borrower_student__student_code__icontains=search)
            | Q(borrower_staff__full_name__icontains=search)
            | Q(borrower_staff__staff_code__icontains=search)
        )
    status_param = str(params.get("status") or "").strip()
    if status_param:
        upper = status_param.upper()
        if upper == "ACTIVE":
            query = query.filter(
                status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE)
            )
        elif upper in LibraryLoan.Status.values:
            query = query.filter(status=upper)
        else:
            _invalid("status", "Invalid loan status filter.")
    overdue_flag = str(params.get("overdue") or "").strip().lower()
    if overdue_flag in ("1", "true", "yes"):
        query = query.filter(status=LibraryLoan.Status.OVERDUE)

    student_param = str(params.get("student") or "").strip()
    if student_param:
        query = query.filter(borrower_student_id=_parse_uuid(student_param, "student"))
    staff_param = str(params.get("staff") or "").strip()
    if staff_param:
        query = query.filter(borrower_staff_id=_parse_uuid(staff_param, "staff"))
    book_param = str(params.get("book") or "").strip()
    if book_param:
        query = query.filter(book_id=_parse_uuid(book_param, "book"))
    campus_param = str(params.get("campus") or "").strip()
    if campus_param:
        query = query.filter(book__campus_id=_parse_uuid(campus_param, "campus"))
    borrower_type = str(params.get("borrower_type") or "").strip().lower()
    if borrower_type == "student":
        query = query.filter(borrower_student__isnull=False)
    elif borrower_type == "staff":
        query = query.filter(borrower_staff__isnull=False)

    return query


def loans_summary(memberships, actor):
    base = _visible_loans_queryset(memberships, actor)
    return {
        "total": base.count(),
        "issued": base.filter(status=LibraryLoan.Status.ISSUED).count(),
        "overdue": base.filter(status=LibraryLoan.Status.OVERDUE).count(),
        "returned": base.filter(status=LibraryLoan.Status.RETURNED).count(),
    }


def issue_loan(payload, memberships, actor):
    _assert_write(memberships)
    sync_overdue_loans()

    raw_book = payload.get("book_id") or payload.get("book")
    if not raw_book:
        _invalid("book_id", "Select a book to issue.")
    book_id = _parse_uuid(raw_book, "book_id")

    student, staff = _resolve_borrower(payload)
    due_date = _parse_due_date(payload.get("due_date"))
    notes = _optional_text(payload.get("notes"), "notes", max_len=300)

    today = monrovia_today()
    initial_status = (
        LibraryLoan.Status.OVERDUE if due_date < today else LibraryLoan.Status.ISSUED
    )

    with transaction.atomic():
        book = (
            LibraryBook.objects.select_for_update()
            .filter(pk=book_id)
            .first()
        )
        if book is None:
            raise NotFound("Library book was not found.")
        _assert_write(memberships, book.campus_id)

        if student is not None:
            if student.status in (Student.Status.WITHDRAWN, Student.Status.GRADUATED):
                raise EnvelopeError(
                    400,
                    "borrower_inactive",
                    "Cannot issue a book to a withdrawn or graduated student.",
                )
            if student.campus_id != book.campus_id:
                raise EnvelopeError(
                    400,
                    "campus_mismatch",
                    f"{student.full_name} belongs to {student.campus.name}, not {book.campus.name}.",
                )
            duplicate = LibraryLoan.objects.filter(
                book=book,
                borrower_student=student,
                status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE),
            ).exists()
            if duplicate:
                raise EnvelopeError(
                    400,
                    "duplicate_active_loan",
                    f"{student.full_name} already has an active loan for this book.",
                )
            other_overdue = LibraryLoan.objects.filter(
                borrower_student=student,
                status=LibraryLoan.Status.OVERDUE,
            ).count()
        else:
            if staff.employment_status != StaffProfile.EmploymentStatus.ACTIVE:
                raise EnvelopeError(
                    400,
                    "borrower_inactive",
                    "Cannot issue a book to an inactive staff member.",
                )
            if staff.campus_id is not None and staff.campus_id != book.campus_id:
                raise EnvelopeError(
                    400,
                    "campus_mismatch",
                    f"{staff.full_name} belongs to {staff.campus.name}, not {book.campus.name}.",
                )
            duplicate = LibraryLoan.objects.filter(
                book=book,
                borrower_staff=staff,
                status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE),
            ).exists()
            if duplicate:
                raise EnvelopeError(
                    400,
                    "duplicate_active_loan",
                    f"{staff.full_name} already has an active loan for this book.",
                )
            other_overdue = LibraryLoan.objects.filter(
                borrower_staff=staff,
                status=LibraryLoan.Status.OVERDUE,
            ).count()

        if book.available_copies <= 0:
            raise EnvelopeError(
                400,
                "no_copies_available",
                "No available copies remain for this book.",
            )

        updated = LibraryBook.objects.filter(
            pk=book.pk,
            available_copies__gt=0,
        ).update(
            available_copies=F("available_copies") - 1,
            updated_at=timezone.now(),
        )
        if not updated:
            raise EnvelopeError(
                400,
                "no_copies_available",
                "No available copies remain for this book.",
            )

        loan = LibraryLoan.objects.create(
            book=book,
            borrower_student=student,
            borrower_staff=staff,
            issued_by=actor,
            issued_at=timezone.now(),
            due_date=due_date,
            status=initial_status,
            notes=notes,
        )
        borrower_name = student.full_name if student is not None else staff.full_name
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, WRITE_ROLES),
            campus_id=book.campus_id,
            app_scope="demo",
            module="library",
            entity_type="library_loan",
            entity_id=loan.pk,
            action="issued",
            after_json={
                "book_code": book.code,
                "borrower": borrower_name,
                "due_date": due_date.isoformat(),
                "status": initial_status,
            },
            headline=f"{_actor_name(actor)} issued {book.title} to {borrower_name}",
        )

    loan = _visible_loans_queryset(memberships, actor).get(pk=loan.pk)
    return loan_payload(loan, borrower_other_overdue_count=other_overdue)


def return_loan(loan_id, memberships, actor):
    _assert_write(memberships)
    with transaction.atomic():
        loan = (
            LibraryLoan.objects.select_for_update()
            .filter(pk=loan_id)
            .first()
        )
        if loan is None:
            raise NotFound("Library loan was not found.")
        book = LibraryBook.objects.select_for_update().get(pk=loan.book_id)
        _assert_write(memberships, book.campus_id)

        if loan.status == LibraryLoan.Status.RETURNED or loan.returned_at is not None:
            raise EnvelopeError(
                400,
                "already_returned",
                "This copy has already been returned.",
            )

        if book.available_copies < book.total_copies:
            book.available_copies += 1
            book.save(update_fields=["available_copies", "updated_at"])

        loan.status = LibraryLoan.Status.RETURNED
        loan.returned_at = timezone.now()
        loan.save(update_fields=["status", "returned_at", "updated_at"])

        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, WRITE_ROLES),
            campus_id=book.campus_id,
            app_scope="demo",
            module="library",
            entity_type="library_loan",
            entity_id=loan.pk,
            action="returned",
            after_json={
                "book_code": book.code,
                "available_copies": book.available_copies,
                "status": loan.status,
            },
            headline=f"{_actor_name(actor)} recorded return of {book.title} ({book.code})",
        )

    loan = _visible_loans_queryset(memberships, actor).get(pk=loan.pk)
    return loan_payload(loan)


def _student_material_q(student):
    if student is None or student.current_classroom_id is None:
        return Q(pk__in=[])
    classroom = student.current_classroom
    grade = classroom.grade_level
    if grade.name in SENIOR_HIGH:
        if classroom.department_id:
            return Q(grade_level_id=grade.pk) & (
                Q(department__isnull=True) | Q(department_id=classroom.department_id)
            )
        return Q(grade_level_id=grade.pk, department__isnull=True)
    return Q(grade_level_id=grade.pk, department__isnull=True)


def _student_can_access_material(student, material):
    if student is None or student.current_classroom_id is None:
        return False
    classroom = student.current_classroom
    if material.grade_level_id != classroom.grade_level_id:
        return False
    if classroom.grade_level.name in SENIOR_HIGH:
        if material.department_id is not None and material.department_id != classroom.department_id:
            return False
        return True
    return material.department_id is None


def _visible_materials_queryset(memberships, actor):
    roles = _roles(memberships)
    query = LibraryMaterial.objects.select_related(
        "subject",
        "grade_level",
        "department",
        "uploaded_by",
    )
    if roles.intersection(STAFF_READ_ROLES):
        return query
    if PARENT in roles:
        children = _linked_students_for_parent(actor)
        if not children:
            return LibraryMaterial.objects.none()
        combined = Q(pk__in=[])
        for child in children:
            combined |= _student_material_q(child)
        return query.filter(combined).distinct()
    if STUDENT in roles:
        student = _student_for_user(actor)
        return query.filter(_student_material_q(student))
    return LibraryMaterial.objects.none()


def _teacher_assignments(actor):
    if actor is None:
        return set()
    scopes = set()
    for subject_id, grade_id, dept_id in ClassSubjectAssignment.objects.filter(
        teacher_id=actor.pk
    ).values_list("subject_id", "classroom__grade_level_id", "classroom__department_id"):
        scopes.add((subject_id, grade_id, dept_id))
    for subject_id, grade_id, dept_id in TimetableSlot.objects.filter(
        teacher_id=actor.pk
    ).values_list("subject_id", "classroom__grade_level_id", "classroom__department_id"):
        scopes.add((subject_id, grade_id, dept_id))
    return scopes


def _teacher_allows_target(scopes, subject_id, grade_level, department):
    if grade_level.name in SENIOR_HIGH:
        if department is None:
            return any(
                s_id == subject_id and g_id == grade_level.pk
                for s_id, g_id, _ in scopes
            )
        return (subject_id, grade_level.pk, department.pk) in scopes
    return (subject_id, grade_level.pk, None) in scopes


def upload_options_for_actor(memberships, actor):
    roles = _roles(memberships)
    unrestricted = bool(roles.intersection(WRITE_ROLES))
    all_subjects = [
        {"id": str(s.pk), "code": s.code, "name": s.name}
        for s in Subject.objects.all()
    ]
    all_grades = [
        {
            "id": str(g.pk),
            "name": g.name,
            "is_senior_high": g.name in SENIOR_HIGH,
        }
        for g in GradeLevel.objects.all()
    ]
    all_departments = [
        {"id": str(d.pk), "name": d.name}
        for d in Department.objects.all()
    ]
    if unrestricted:
        return {
            "can_upload": True,
            "unrestricted": True,
            "subjects": all_subjects,
            "grade_levels": all_grades,
            "departments": all_departments,
            "teacher_scopes": [],
        }
    if TEACHER in roles:
        scopes = _teacher_assignments(actor)
        subject_ids = {s for s, _, _ in scopes}
        grade_ids = {g for _, g, _ in scopes}
        dept_ids = {d for _, _, d in scopes if d is not None}
        return {
            "can_upload": bool(scopes),
            "unrestricted": False,
            "subjects": [s for s in all_subjects if UUID(s["id"]) in subject_ids],
            "grade_levels": [g for g in all_grades if UUID(g["id"]) in grade_ids],
            "departments": [d for d in all_departments if UUID(d["id"]) in dept_ids],
            "teacher_scopes": [
                {
                    "subject_id": str(s),
                    "grade_level_id": str(g),
                    "department_id": str(d) if d else None,
                }
                for s, g, d in sorted(
                    scopes,
                    key=lambda item: (str(item[0]), str(item[1]), str(item[2] or "")),
                )
            ],
        }
    return {
        "can_upload": False,
        "unrestricted": False,
        "subjects": [],
        "grade_levels": [],
        "departments": [],
        "teacher_scopes": [],
    }


def list_materials_queryset(params, memberships, actor):
    _assert_read(memberships)
    query = _visible_materials_queryset(memberships, actor)

    search = str(params.get("search") or params.get("q") or "").strip()
    if search:
        query = query.filter(
            Q(title__icontains=search)
            | Q(subject__name__icontains=search)
            | Q(grade_level__name__icontains=search)
            | Q(department__name__icontains=search)
            | Q(original_filename__icontains=search)
        )
    subject = str(params.get("subject") or "").strip()
    if subject:
        query = query.filter(subject_id=_parse_uuid(subject, "subject"))
    grade_level = str(params.get("grade_level") or "").strip()
    if grade_level:
        query = query.filter(grade_level_id=_parse_uuid(grade_level, "grade_level"))
    department = str(params.get("department") or "").strip()
    if department:
        query = query.filter(department_id=_parse_uuid(department, "department"))
    return query


def upload_material(payload, pdf_file, memberships, actor):
    roles = _roles(memberships)
    if not roles.intersection(UPLOAD_ROLES):
        raise PermissionDenied()

    title = _required_text(payload.get("title"), "title", max_len=200)
    subject = _resolve_subject(payload.get("subject_id") or payload.get("subject"))
    grade_level = _resolve_grade_level(
        payload.get("grade_level_id") or payload.get("grade_level")
    )
    department = _optional_department(
        payload.get("department_id") if "department_id" in payload else payload.get("department")
    )
    if department is not None and grade_level.name not in SENIOR_HIGH:
        _invalid(
            "department_id",
            "Departments apply only to Grade 10 through Grade 12 materials.",
        )

    if not roles.intersection(WRITE_ROLES):
        scopes = _teacher_assignments(actor)
        if not _teacher_allows_target(scopes, subject.pk, grade_level, department):
            raise PermissionDenied(
                "Teachers can upload PDFs only for subjects, grades, and departments they teach."
            )

    if pdf_file is None:
        _invalid("pdf_file", "Select a PDF file to upload.")
    _validate_pdf_upload(pdf_file)

    original_name = os.path.basename(getattr(pdf_file, "name", "") or "material.pdf")[:255]
    file_size = int(getattr(pdf_file, "size", 0) or 0)

    with transaction.atomic():
        material = LibraryMaterial.objects.create(
            title=title,
            subject=subject,
            grade_level=grade_level,
            department=department,
            pdf_file=pdf_file,
            original_filename=original_name,
            file_size=file_size,
            uploaded_by=actor,
        )
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, UPLOAD_ROLES),
            campus_id=None,
            app_scope="demo",
            module="library",
            entity_type="library_material",
            entity_id=material.pk,
            action="uploaded",
            after_json={
                "title": material.title,
                "subject": subject.name,
                "grade_level": grade_level.name,
                "department": department.name if department else None,
            },
            headline=f"{_actor_name(actor)} uploaded study PDF {material.title} ({grade_level.name})",
        )
    material = LibraryMaterial.objects.select_related(
        "subject", "grade_level", "department", "uploaded_by"
    ).get(pk=material.pk)
    return material_payload(material)


def _local_seed_material_path(file_name):
    if not settings.DEBUG or not file_name or not file_name.startswith("library/materials/seed/"):
        return None
    media_root = Path(getattr(settings, "MEDIA_ROOT", "") or "media").resolve()
    candidate = (media_root / file_name).resolve()
    try:
        candidate.relative_to(media_root)
    except ValueError:
        return None
    return candidate


def delete_material(material_id, memberships, actor):
    roles = _roles(memberships)
    if not roles.intersection(UPLOAD_ROLES):
        raise PermissionDenied()
    material = LibraryMaterial.objects.filter(pk=material_id).first()
    if material is None:
        raise NotFound("Study material was not found.")
    if not roles.intersection(WRITE_ROLES):
        if material.uploaded_by_id != actor.pk:
            raise PermissionDenied("You can delete only study materials you uploaded.")
    title = material.title
    storage = material.pdf_file.storage if material.pdf_file else None
    file_name = material.pdf_file.name if material.pdf_file else ""
    with transaction.atomic():
        material.delete()
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships, UPLOAD_ROLES),
            campus_id=None,
            app_scope="demo",
            module="library",
            entity_type="library_material",
            entity_id=material_id,
            action="deleted",
            headline=f"{_actor_name(actor)} deleted study PDF {title}",
        )
    if storage and file_name:
        still_referenced = LibraryMaterial.objects.filter(pdf_file=file_name).exists()
        if not still_referenced:
            local_path = _local_seed_material_path(file_name)
            if local_path is not None:
                try:
                    local_path.unlink(missing_ok=True)
                except Exception:
                    pass
            else:
                try:
                    storage.delete(file_name)
                except Exception:
                    pass


def open_material_file(material_id, memberships, actor):
    _assert_read(memberships)
    material = (
        LibraryMaterial.objects.select_related("grade_level", "department", "subject")
        .filter(pk=material_id)
        .first()
    )
    if material is None:
        raise NotFound("Study material was not found.")

    roles = _roles(memberships)
    if not roles.intersection(STAFF_READ_ROLES):
        allowed = False
        if PARENT in roles:
            allowed = any(
                _student_can_access_material(child, material)
                for child in _linked_students_for_parent(actor)
            )
        elif STUDENT in roles:
            allowed = _student_can_access_material(_student_for_user(actor), material)
        if not allowed:
            raise PermissionDenied(
                "You can access only study materials matching your grade and department."
            )

    if not material.pdf_file or not material.pdf_file.name:
        raise NotFound("PDF file is missing for this study material.")
    local_path = _local_seed_material_path(material.pdf_file.name)
    if local_path is not None and local_path.is_file():
        content = local_path.read_bytes()
    else:
        with material.pdf_file.open("rb") as handle:
            content = handle.read()
    filename = material.original_filename or os.path.basename(material.pdf_file.name) or "material.pdf"
    if not filename.lower().endswith(".pdf"):
        filename = f"{filename}.pdf"
    safe_filename = filename.replace('"', "").replace("\n", "").replace("\r", "")
    return content, safe_filename


def _validate_pdf_upload(pdf_file):
    name = str(getattr(pdf_file, "name", "") or "").lower()
    if not name.endswith(".pdf"):
        _invalid("pdf_file", "Only .pdf files are supported.")
    size = int(getattr(pdf_file, "size", 0) or 0)
    if size <= 0:
        _invalid("pdf_file", "Uploaded PDF file is empty.")
    if size > MAX_PDF_BYTES:
        _invalid("pdf_file", "PDF file must be 20 MB or smaller.")
    pos = pdf_file.tell() if hasattr(pdf_file, "tell") else None
    header = pdf_file.read(5)
    if hasattr(pdf_file, "seek"):
        pdf_file.seek(pos or 0)
    if header != b"%PDF-":
        _invalid("pdf_file", "Uploaded file is not a valid PDF document.")


def _resolve_borrower(payload):
    student_raw = payload.get("borrower_student_id")
    staff_raw = payload.get("borrower_staff_id")
    borrower_type = str(payload.get("borrower_type") or "").strip().lower()
    borrower_id = payload.get("borrower_id")

    if borrower_type and borrower_id:
        if borrower_type == "student":
            student_raw = borrower_id
        elif borrower_type == "staff":
            staff_raw = borrower_id
        else:
            _invalid("borrower_type", "Borrower type must be student or staff.")

    if bool(student_raw) == bool(staff_raw):
        _invalid("borrower_id", "Select exactly one student or staff borrower.")

    if student_raw:
        uid = _parse_uuid(student_raw, "borrower_id")
        student = Student.objects.select_related("campus").filter(pk=uid).first()
        if student is None:
            _invalid("borrower_id", "Student borrower was not found.")
        return student, None

    uid = _parse_uuid(staff_raw, "borrower_id")
    staff = StaffProfile.objects.select_related("campus").filter(pk=uid).first()
    if staff is None:
        _invalid("borrower_id", "Staff borrower was not found.")
    return None, staff


def _parse_due_date(raw):
    if raw in (None, ""):
        return monrovia_today() + timedelta(days=DEFAULT_LOAN_DAYS)
    parsed = parse_date(str(raw).strip())
    if parsed is None:
        _invalid("due_date", "Enter a valid due date (YYYY-MM-DD).")
    return parsed


def _resolve_campus(raw):
    if not raw:
        _invalid("campus_id", "Campus is required.")
    uid = _parse_uuid(raw, "campus_id")
    campus = Campus.objects.filter(pk=uid).first()
    if campus is None:
        _invalid("campus_id", "Campus was not found.")
    return campus


def _optional_grade_level(raw):
    if raw in (None, ""):
        return None
    uid = _parse_uuid(raw, "grade_level_id")
    grade = GradeLevel.objects.filter(pk=uid).first()
    if grade is None:
        _invalid("grade_level_id", "Grade level was not found.")
    return grade


def _resolve_grade_level(raw):
    if raw in (None, ""):
        _invalid("grade_level_id", "Grade level is required.")
    return _optional_grade_level(raw)


def _resolve_subject(raw):
    if raw in (None, ""):
        _invalid("subject_id", "Subject is required.")
    uid = _parse_uuid(raw, "subject_id")
    subject = Subject.objects.filter(pk=uid).first()
    if subject is None:
        _invalid("subject_id", "Subject was not found.")
    return subject


def _optional_department(raw):
    if raw in (None, ""):
        return None
    uid = _parse_uuid(raw, "department_id")
    dept = Department.objects.filter(pk=uid).first()
    if dept is None:
        _invalid("department_id", "Department was not found.")
    return dept


def _required_text(raw, field, *, max_len):
    if raw is None or not isinstance(raw, str):
        _invalid(field, f"{field.replace('_', ' ').title()} is required.")
    cleaned = raw.strip()
    if not cleaned:
        _invalid(field, f"{field.replace('_', ' ').title()} is required.")
    if len(cleaned) > max_len:
        _invalid(field, f"{field.replace('_', ' ').title()} is too long.")
    return cleaned


def _optional_text(raw, field, *, max_len):
    if raw is None:
        return ""
    if not isinstance(raw, str):
        _invalid(field, f"{field.replace('_', ' ').title()} must be text.")
    cleaned = raw.strip()
    if len(cleaned) > max_len:
        _invalid(field, f"{field.replace('_', ' ').title()} is too long.")
    return cleaned


def _positive_int(raw, field, *, minimum=1):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        _invalid(field, f"{field.replace('_', ' ').title()} must be a whole number.")
    if value < minimum:
        _invalid(field, f"{field.replace('_', ' ').title()} must be at least {minimum}.")
    if value > 32767:
        _invalid(field, f"{field.replace('_', ' ').title()} is too large.")
    return value
