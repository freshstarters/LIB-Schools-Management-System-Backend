"""Role-scoped global search across school records."""

from django.db.models import Q
from rest_framework.exceptions import PermissionDenied, ValidationError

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
from demo.models import AdmissionApplicant, LibraryBook, PaymentReceipt
from demo.service import admissions_service as admissions
from demo.service import guardian_service as guardians
from demo.service import staff_service as staff
from demo.service import student_service as students
from demo.service import timetable_service as timetable
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.dashboard_service import _can_see_finance, _roles

SEARCH_ROLES = frozenset(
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


def search(memberships, q, *, limit=8):
    roles = _roles(memberships)
    if not roles.intersection(SEARCH_ROLES):
        raise PermissionDenied()
    text = (q or "").strip()
    if len(text) < 2:
        raise ValidationError({"q": ["Enter at least 2 characters."]})

    hits = []
    hits.extend(_students(memberships, text, limit))
    hits.extend(_applicants(memberships, text, limit))
    hits.extend(_guardians(memberships, text, limit))
    hits.extend(_classes(memberships, text, limit))
    hits.extend(_staff(memberships, text, limit))
    if _can_see_finance(memberships):
        hits.extend(_receipts(memberships, text, limit))
    hits.extend(_books(memberships, text, limit))
    return hits[:limit]


def _students(memberships, text, limit):
    rows = (
        students.students_for_actor(memberships)
        .filter(status__in=ROSTER_STATUSES)
        .filter(Q(full_name__icontains=text) | Q(student_code__icontains=text))
        .select_related("current_classroom__grade_level")[:limit]
    )
    out = []
    for row in rows:
        grade = None
        if row.current_classroom and row.current_classroom.grade_level:
            grade = row.current_classroom.grade_level.name
        out.append(
            {
                "type": "student",
                "id": str(row.pk),
                "title": row.full_name,
                "meta": f"{grade or 'Unassigned'} · {row.student_code}",
                "href": f"/students/{row.pk}",
            }
        )
    return out


def _applicants(memberships, text, limit):
    if not _roles(memberships).intersection(admissions.READ_ROLES):
        return []
    rows = (
        admissions._applicants_for_actor(memberships)
        .filter(
            Q(full_name__icontains=text)
            | Q(guardian_name__icontains=text)
            | Q(guardian_phone__icontains=text)
            | Q(target_grade__name__icontains=text)
        )[:limit]
    )
    return [
        {
            "type": "applicant",
            "id": str(row.pk),
            "title": row.full_name,
            "meta": f"{row.target_grade.name} · {admissions.STAGE_LABEL.get(row.stage, row.stage)}",
            "href": f"/admissions/{row.pk}",
        }
        for row in rows
    ]


def _guardians(memberships, text, limit):
    rows = guardians.guardians_for_actor(memberships).filter(
        Q(full_name__icontains=text)
        | Q(phone__icontains=text)
        | Q(email__icontains=text)
        | Q(residential_zone__icontains=text)
    )[:limit]
    return [
        {
            "type": "guardian",
            "id": str(row.pk),
            "title": row.full_name,
            "meta": f"{row.phone} · {row.residential_zone or 'Monrovia'}",
            "href": f"/parents/{row.pk}",
        }
        for row in rows
    ]


def _classes(memberships, text, limit):
    rows = timetable.classrooms_for_actor(memberships).filter(
        Q(section_name__icontains=text)
        | Q(room_label__icontains=text)
        | Q(grade_level__name__icontains=text)
    ).select_related("grade_level", "campus")[:limit]
    return [
        {
            "type": "class",
            "id": str(row.pk),
            "title": row.display_name,
            "meta": f"{row.campus.name} · {row.grade_level.name}",
            "href": f"/classes?tab=roster&classroom={row.pk}",
        }
        for row in rows
    ]


def _staff(memberships, text, limit):
    rows = staff.staff_for_actor(memberships).filter(
        Q(full_name__icontains=text)
        | Q(staff_code__icontains=text)
        | Q(email__icontains=text)
        | Q(phone__icontains=text)
    )[:limit]
    return [
        {
            "type": "staff",
            "id": str(row.pk),
            "title": row.full_name,
            "meta": f"{row.role} · {row.staff_code}",
            "href": f"/teachers/{row.pk}",
        }
        for row in rows
    ]


def _receipts(memberships, text, limit):
    visible = students.students_for_actor(memberships)
    rows = (
        PaymentReceipt.objects.filter(
            status=PaymentReceipt.Status.CONFIRMED,
            invoice__student__in=visible,
        )
        .filter(
            Q(receipt_number__icontains=text)
            | Q(reference_number__icontains=text)
            | Q(invoice__student__full_name__icontains=text)
            | Q(invoice__invoice_number__icontains=text)
        )
        .select_related("invoice__student")[:limit]
    )
    return [
        {
            "type": "receipt",
            "id": str(row.pk),
            "title": f"{row.receipt_number} · {row.invoice.student.full_name}",
            "meta": f"LRD {row.settled_amount_lrd:,.2f}",
            "href": "/fees",
        }
        for row in rows
    ]


def _books(memberships, text, limit):
    rows = LibraryBook.objects.filter(
        Q(title__icontains=text)
        | Q(author__icontains=text)
        | Q(code__icontains=text)
        | Q(subject__icontains=text)
    ).select_related("campus")[:limit]
    return [
        {
            "type": "book",
            "id": str(row.pk),
            "title": row.title,
            "meta": f"{row.code} · {row.campus.name}",
            "href": "/library",
        }
        for row in rows
    ]
