"""WAEC / WASSCE (Grade 12) and LJHSCE (Grade 9) candidate readiness service."""

from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
    campus_matches,
)
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    Campus,
    ClassSubjectAssignment,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
    Subject,
    TermSummary,
    WaecCandidate,
)
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.finance_read import ACTIVE_INVOICE, balance_lrd

READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        BUSINESS_MANAGER,
        TEACHER,
        PARENT,
        STUDENT,
    }
)
STAFF_WIDE_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        BUSINESS_MANAGER,
    }
)
ACADEMIC_WRITE_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION})
FEE_WRITE_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})
FINANCE_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})
GRADEBOOK_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        PARENT,
        STUDENT,
    }
)

ACADEMIC_EDIT_FIELDS = frozenset(
    {
        "candidate_number",
        "registered_subjects",
        "lab_practical_complete",
        "mock_avg",
        "documents_complete",
        "missing_document_label",
        "notes",
    }
)
WAEC_GRADE_NAMES = {"Grade 9": WaecCandidate.ExamLevel.LJHSCE_G9, "Grade 12": WaecCandidate.ExamLevel.WASSCE_G12}
DEFAULT_SUBJECTS = ["English Language", "Mathematics"]


def _roles(memberships):
    return {row.role for row in memberships}


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _actor_role(memberships):
    roles = _roles(memberships)
    for candidate in (
        PRINCIPAL,
        VP_INSTRUCTION,
        BUSINESS_MANAGER,
        REGISTRAR,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        PARENT,
        STUDENT,
    ):
        if candidate in roles:
            return candidate
    return ""


def _config():
    config = SchoolConfig.objects.select_related("academic_year").first()
    if config is None:
        raise EnvelopeError(
            503,
            "school_config_missing",
            "School settings are not configured.",
        )
    return config


def _pass_threshold(pass_threshold=None):
    if pass_threshold is not None:
        return Decimal(str(pass_threshold))
    config = SchoolConfig.objects.only("pass_threshold").first()
    return Decimal("70") if config is None else config.pass_threshold


def compute_readiness(
    *,
    exam_fee_status,
    documents_complete,
    mock_avg,
    lab_practical_complete,
    exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
    pass_threshold=None,
):
    threshold = _pass_threshold(pass_threshold)
    lab_ok = (
        True
        if exam_level == WaecCandidate.ExamLevel.LJHSCE_G9
        else bool(lab_practical_complete)
    )
    mock_ok = mock_avg is not None and Decimal(str(mock_avg)) >= threshold
    academic_ok = bool(documents_complete) and lab_ok and mock_ok
    if not academic_ok:
        return WaecCandidate.Readiness.AT_RISK
    if exam_fee_status in {
        WaecCandidate.FeeStatus.UNPAID,
        WaecCandidate.FeeStatus.PARTIAL,
    }:
        return WaecCandidate.Readiness.FEE_PENDING
    return WaecCandidate.Readiness.READY


def apply_readiness(candidate, *, pass_threshold=None):
    candidate.readiness_status = compute_readiness(
        exam_fee_status=candidate.exam_fee_status,
        documents_complete=candidate.documents_complete,
        mock_avg=candidate.mock_avg,
        lab_practical_complete=candidate.lab_practical_complete,
        exam_level=candidate.exam_level,
        pass_threshold=pass_threshold,
    )
    return candidate


def recompute_all_readiness(*, pass_threshold=None):
    threshold = _pass_threshold(pass_threshold)
    candidates = list(WaecCandidate.objects.all())
    changed = []
    for candidate in candidates:
        before = candidate.readiness_status
        apply_readiness(candidate, pass_threshold=threshold)
        if candidate.readiness_status != before:
            changed.append(candidate)
    if changed:
        WaecCandidate.objects.bulk_update(changed, ["readiness_status"], batch_size=500)
    return len(changed)


def _visible_students(memberships, actor, *, active_only=True):
    roles = _roles(memberships)
    query = Student.objects.filter(status__in=ROSTER_STATUSES) if active_only else Student.objects.all()
    if roles & STAFF_WIDE_ROLES:
        granted = [m for m in memberships if m.role in STAFF_WIDE_ROLES]
        if any(m.campus_id is None for m in granted):
            return query
        campus_ids = [m.campus_id for m in granted if m.campus_id is not None]
        return query.filter(campus_id__in=campus_ids)
    if TEACHER in roles:
        teacher_filter = Q(current_classroom__homeroom_teacher=actor) | Q(
            current_classroom__subject_assignments__teacher=actor
        )
        granted = [m for m in memberships if m.role == TEACHER]
        if any(m.campus_id is None for m in granted):
            return query.filter(teacher_filter).distinct()
        campus_ids = [m.campus_id for m in granted if m.campus_id is not None]
        return query.filter(campus_id__in=campus_ids).filter(teacher_filter).distinct()
    if PARENT in roles:
        linked = StudentGuardianLink.objects.filter(guardian__user=actor).values_list(
            "student_id", flat=True
        )
        return query.filter(pk__in=linked)
    if STUDENT in roles:
        return query.filter(user=actor)
    return query.none()


def _resolve_year(raw_year_id, config):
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


def _permissions(memberships):
    roles = _roles(memberships)
    return {
        "can_create": bool(roles & ACADEMIC_WRITE_ROLES),
        "can_sync": bool(roles & ACADEMIC_WRITE_ROLES),
        "can_edit_academic": bool(roles & ACADEMIC_WRITE_ROLES),
        "can_edit_fee": bool(roles & FEE_WRITE_ROLES),
        "can_delete": bool(roles & ACADEMIC_WRITE_ROLES),
        "can_see_finance": bool(roles & FINANCE_ROLES),
    }


def _serialize_candidate(candidate, *, can_see_finance, gradebook_avg=None):
    student = candidate.student
    classroom = student.current_classroom
    campus = student.campus
    return {
        "id": str(candidate.pk),
        "student_id": str(student.pk),
        "student_code": student.student_code,
        "student_name": student.full_name,
        "student_status": student.status,
        "campus_id": str(campus.pk) if campus else None,
        "campus_name": campus.name if campus else "",
        "classroom_id": str(classroom.pk) if classroom else None,
        "classroom_name": classroom.display_name if classroom else "",
        "academic_year_id": str(candidate.academic_year_id),
        "exam_level": candidate.exam_level,
        "exam_level_label": candidate.get_exam_level_display(),
        "candidate_number": candidate.candidate_number,
        "registered_subjects": list(candidate.registered_subjects or []),
        "lab_practical_complete": candidate.lab_practical_complete,
        "lab_required": candidate.exam_level == WaecCandidate.ExamLevel.WASSCE_G12,
        "mock_avg": None if candidate.mock_avg is None else float(candidate.mock_avg),
        "gradebook_yearly_avg": gradebook_avg,
        "exam_fee_status": candidate.exam_fee_status,
        "balance_lrd": balance_lrd(student) if can_see_finance else None,
        "documents_complete": candidate.documents_complete,
        "missing_document_label": candidate.missing_document_label,
        "readiness_status": candidate.readiness_status,
        "notes": candidate.notes,
        "updated_at": candidate.updated_at.isoformat(),
    }


def _summary(candidates, pass_threshold):
    total = len(candidates)
    ready = sum(1 for row in candidates if row.readiness_status == WaecCandidate.Readiness.READY)
    fee_pending = sum(
        1 for row in candidates if row.readiness_status == WaecCandidate.Readiness.FEE_PENDING
    )
    at_risk = sum(1 for row in candidates if row.readiness_status == WaecCandidate.Readiness.AT_RISK)
    fee_paid = sum(1 for row in candidates if row.exam_fee_status == WaecCandidate.FeeStatus.PAID)
    mock_passing = sum(
        1
        for row in candidates
        if row.mock_avg is not None and Decimal(str(row.mock_avg)) >= pass_threshold
    )
    g12 = [row for row in candidates if row.exam_level == WaecCandidate.ExamLevel.WASSCE_G12]
    lab_complete_g12 = sum(1 for row in g12 if row.lab_practical_complete)
    return {
        "total": total,
        "ready": ready,
        "fee_pending": fee_pending,
        "at_risk": at_risk,
        "attention": fee_pending + at_risk,
        "fee_paid": fee_paid,
        "mock_passing": mock_passing,
        "lab_complete_g12": lab_complete_g12,
        "g12_total": len(g12),
    }


def _classroom_subjects(classroom_id):
    if not classroom_id:
        return list(DEFAULT_SUBJECTS)
    names = list(
        ClassSubjectAssignment.objects.filter(classroom_id=classroom_id)
        .select_related("subject")
        .order_by("subject__sort_order", "subject__name")
        .values_list("subject__name", flat=True)
    )
    return names or list(DEFAULT_SUBJECTS)


def _invoice_fee_status(student_id, academic_year_id):
    invoices = list(
        StudentInvoice.objects.filter(
            student_id=student_id,
            academic_year_id=academic_year_id,
            status__in=ACTIVE_INVOICE,
        ).order_by("-created_at")
    )
    if not invoices:
        return WaecCandidate.FeeStatus.UNPAID
    if all(row.status == StudentInvoice.Status.PAID for row in invoices):
        return WaecCandidate.FeeStatus.PAID
    if any(
        row.status in {StudentInvoice.Status.PARTIAL, StudentInvoice.Status.PAID}
        for row in invoices
    ):
        return WaecCandidate.FeeStatus.PARTIAL
    return WaecCandidate.FeeStatus.UNPAID


def _gradebook_averages(student_ids, academic_year_id, roles):
    if not (roles & GRADEBOOK_ROLES) or not student_ids:
        return {}
    rows = TermSummary.objects.filter(
        classroom__academic_year_id=academic_year_id,
        student_id__in=student_ids,
    ).order_by("updated_at").values_list("student_id", "yearly_avg")
    return {
        student_id: None if avg is None else float(avg)
        for student_id, avg in rows
    }


def list_candidates(params, memberships, actor):
    config = _config()
    year = _resolve_year(params.get("academic_year_id"), config)
    is_current_year = config.academic_year_id == year.pk
    roles = _roles(memberships)
    perms = _permissions(memberships)

    visible_students = _visible_students(memberships, actor, active_only=is_current_year)
    base_qs = WaecCandidate.objects.filter(
        academic_year=year,
        student__in=visible_students,
    ).select_related(
        "student__campus",
        "student__current_classroom__grade_level",
    )

    campus_id = (params.get("campus_id") or "").strip()
    if campus_id:
        parsed_campus = _parse_uuid(campus_id, "campus_id")
        if not Campus.objects.filter(pk=parsed_campus).exists():
            raise NotFound("Campus not found.")
        if roles & STAFF_WIDE_ROLES and not campus_matches(memberships, STAFF_WIDE_ROLES, parsed_campus):
            raise PermissionDenied("You do not have access to this campus.")
        base_qs = base_qs.filter(student__campus_id=parsed_campus)

    exam_level = (params.get("exam_level") or "").strip()
    if exam_level:
        allowed_levels = {choice.value for choice in WaecCandidate.ExamLevel}
        if exam_level not in allowed_levels:
            _invalid("exam_level", "Choose ljhsce_g9 or wassce_g12.")
        base_qs = base_qs.filter(exam_level=exam_level)

    summary_rows = list(base_qs)
    summary = _summary(summary_rows, config.pass_threshold)

    filtered_qs = base_qs
    readiness = (params.get("readiness") or "").strip()
    if readiness:
        if readiness == "attention":
            filtered_qs = filtered_qs.filter(
                readiness_status__in={
                    WaecCandidate.Readiness.FEE_PENDING,
                    WaecCandidate.Readiness.AT_RISK,
                }
            )
        else:
            allowed_readiness = {choice.value for choice in WaecCandidate.Readiness}
            if readiness not in allowed_readiness:
                _invalid("readiness", "Choose ready, fee_pending, at_risk, or attention.")
            filtered_qs = filtered_qs.filter(readiness_status=readiness)

    fee_status = (params.get("exam_fee_status") or "").strip()
    if fee_status:
        allowed_fee = {choice.value for choice in WaecCandidate.FeeStatus}
        if fee_status not in allowed_fee:
            _invalid("exam_fee_status", "Choose paid, partial, or unpaid.")
        filtered_qs = filtered_qs.filter(exam_fee_status=fee_status)

    search = (params.get("q") or params.get("search") or "").strip()
    if search:
        filtered_qs = filtered_qs.filter(
            Q(student__full_name__icontains=search)
            | Q(student__student_code__icontains=search)
            | Q(candidate_number__icontains=search)
        )

    if perms["can_see_finance"]:
        filtered_qs = filtered_qs.prefetch_related(
            Prefetch_students := invoice_prefetch_for_candidate()
        )
        del Prefetch_students

    ordered_qs = filtered_qs.order_by("exam_level", "student__full_name", "candidate_number")
    total_filtered = ordered_qs.count()
    raw_page = (params.get("page") or "").strip() if isinstance(params.get("page"), str) else params.get("page")
    raw_size = (params.get("page_size") or "").strip() if isinstance(params.get("page_size"), str) else params.get("page_size")
    if raw_page not in (None, ""):
        try:
            page = max(1, int(raw_page))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = min(100, max(1, int(raw_size or 50)))
        except (TypeError, ValueError):
            page_size = 50
        total_pages = max(1, (total_filtered + page_size - 1) // page_size)
        page = min(page, total_pages)
        start = (page - 1) * page_size
        page_rows = list(ordered_qs[start : start + page_size])
    else:
        page = 1
        page_size = max(1, total_filtered)
        total_pages = 1
        page_rows = list(ordered_qs)

    student_ids = [row.student_id for row in page_rows]
    gradebook_map = _gradebook_averages(student_ids, year.pk, roles)

    subjects = list(Subject.objects.order_by("sort_order", "name").values_list("name", flat=True))
    return {
        "academic_year_id": str(year.pk),
        "academic_year_label": year.label,
        "is_current_year": is_current_year,
        "pass_threshold": float(config.pass_threshold),
        "summary": summary,
        "permissions": perms,
        "subjects": subjects,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total_filtered,
            "total_pages": total_pages,
        },
        "candidates": [
            _serialize_candidate(
                row,
                can_see_finance=perms["can_see_finance"],
                gradebook_avg=gradebook_map.get(row.student_id),
            )
            for row in page_rows
        ],
    }


def invoice_prefetch_for_candidate():
    from django.db.models import Prefetch

    return Prefetch(
        "student__invoices",
        queryset=StudentInvoice.objects.filter(status__in=ACTIVE_INVOICE).order_by("-created_at"),
        to_attr="active_invoices",
    )


def _load_visible_candidate(candidate_id, memberships, actor):
    parsed_id = _parse_uuid(candidate_id, "candidate_id")
    candidate = (
        WaecCandidate.objects.select_related(
            "student__campus",
            "student__current_classroom__grade_level",
            "academic_year",
        )
        .filter(pk=parsed_id)
        .first()
    )
    if candidate is None:
        raise NotFound("WAEC candidate not found.")
    visible = _visible_students(memberships, actor, active_only=False)
    if not visible.filter(pk=candidate.student_id).exists():
        raise PermissionDenied("You do not have access to this WAEC candidate.")
    return candidate


def _serialize_one(candidate, memberships):
    roles = _roles(memberships)
    can_finance = bool(roles & FINANCE_ROLES)
    gradebook_map = _gradebook_averages([candidate.student_id], candidate.academic_year_id, roles)
    return _serialize_candidate(
        candidate,
        can_see_finance=can_finance,
        gradebook_avg=gradebook_map.get(candidate.student_id),
    )


def get_candidate(candidate_id, memberships, actor):
    candidate = _load_visible_candidate(candidate_id, memberships, actor)
    return _serialize_one(candidate, memberships)


def _validate_subjects(raw):
    if not isinstance(raw, list):
        _invalid("registered_subjects", "Registered subjects must be a list.")
    cleaned = []
    seen = set()
    for item in raw:
        name = str(item or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        cleaned.append(name)
    return cleaned


def _validate_mock_avg(raw):
    if raw is None or raw == "":
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        _invalid("mock_avg", "Enter a numeric mock average between 0 and 100.")
    if value < Decimal("0") or value > Decimal("100"):
        _invalid("mock_avg", "Mock average must be between 0 and 100.")
    return value.quantize(Decimal("0.1"))


def _validate_fee_status(raw):
    value = str(raw or "").strip()
    allowed = {choice.value for choice in WaecCandidate.FeeStatus}
    if value not in allowed:
        _invalid("exam_fee_status", "Choose paid, partial, or unpaid.")
    return value


def _validate_bool(raw, field):
    if not isinstance(raw, bool):
        _invalid(field, "Use true or false.")
    return raw


def create_candidate(payload, memberships, actor):
    roles = _roles(memberships)
    if not (roles & ACADEMIC_WRITE_ROLES):
        raise PermissionDenied("Only Principal or Vice Principal for Instruction can register WAEC candidates.")

    config = _config()
    year = _resolve_year(payload.get("academic_year_id"), config)
    student_id = _parse_uuid(payload.get("student_id"), "student_id")
    student = (
        Student.objects.select_related("campus", "current_classroom__grade_level")
        .filter(pk=student_id)
        .first()
    )
    if student is None:
        raise NotFound("Student not found.")
    if not campus_matches(memberships, ACADEMIC_WRITE_ROLES, student.campus_id):
        raise PermissionDenied("You do not have access to this campus.")
    if student.status not in ROSTER_STATUSES:
        _invalid("student_id", "Only active roster students can be registered as WAEC candidates.")
    grade_name = (
        student.current_classroom.grade_level.name
        if student.current_classroom and student.current_classroom.grade_level
        else ""
    )
    if grade_name not in WAEC_GRADE_NAMES:
        _invalid("student_id", "Only Grade 9 and Grade 12 students can be registered for WAEC.")
    if WaecCandidate.objects.filter(student=student, academic_year=year).exists():
        _invalid("student_id", "This student is already registered for WAEC in this academic year.")

    if "exam_fee_status" in payload and not (roles & FEE_WRITE_ROLES):
        raise PermissionDenied("Only Principal or Business Manager can set WAEC exam fee status.")

    exam_level = WAEC_GRADE_NAMES[grade_name]
    subjects = (
        _validate_subjects(payload["registered_subjects"])
        if "registered_subjects" in payload
        else _classroom_subjects(student.current_classroom_id)
    )
    fee_status = (
        _validate_fee_status(payload["exam_fee_status"])
        if "exam_fee_status" in payload
        else _invoice_fee_status(student.pk, year.pk)
    )
    mock_avg = _validate_mock_avg(payload.get("mock_avg"))
    lab_complete = (
        _validate_bool(payload["lab_practical_complete"], "lab_practical_complete")
        if "lab_practical_complete" in payload
        else False
    )
    docs_complete = (
        _validate_bool(payload["documents_complete"], "documents_complete")
        if "documents_complete" in payload
        else True
    )
    missing_label = str(payload.get("missing_document_label") or "").strip()
    if docs_complete:
        missing_label = ""

    with transaction.atomic():
        candidate = WaecCandidate(
            student=student,
            academic_year=year,
            exam_level=exam_level,
            candidate_number=str(payload.get("candidate_number") or "").strip(),
            registered_subjects=subjects,
            lab_practical_complete=lab_complete,
            mock_avg=mock_avg,
            exam_fee_status=fee_status,
            documents_complete=docs_complete,
            missing_document_label=missing_label,
            notes=str(payload.get("notes") or "").strip(),
        )
        apply_readiness(candidate, pass_threshold=config.pass_threshold)
        candidate.save()
        if not student.is_waec_candidate:
            student.is_waec_candidate = True
            student.save(update_fields=["is_waec_candidate", "updated_at"])
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships),
            campus_id=student.campus_id,
            app_scope="demo",
            module="waec",
            entity_type="waec_candidate",
            entity_id=candidate.pk,
            action="create",
            after_json={
                "student_id": str(student.pk),
                "exam_level": candidate.exam_level,
                "exam_fee_status": candidate.exam_fee_status,
                "readiness_status": candidate.readiness_status,
            },
        )
    return _serialize_one(candidate, memberships)


def update_candidate(candidate_id, payload, memberships, actor):
    roles = _roles(memberships)
    candidate = _load_visible_candidate(candidate_id, memberships, actor)
    student = candidate.student

    if not campus_matches(memberships, ACADEMIC_WRITE_ROLES | FEE_WRITE_ROLES, student.campus_id):
        raise PermissionDenied("You do not have access to update this WAEC candidate.")

    academic_keys = set(payload.keys()) & ACADEMIC_EDIT_FIELDS
    fee_keys = set(payload.keys()) & {"exam_fee_status"}
    if academic_keys and not (roles & ACADEMIC_WRITE_ROLES):
        raise PermissionDenied(
            "Only Principal or Vice Principal for Instruction can edit academic readiness fields."
        )
    if fee_keys and not (roles & FEE_WRITE_ROLES):
        raise PermissionDenied(
            "Only Principal or Business Manager can edit WAEC exam fee status."
        )

    before = {
        "candidate_number": candidate.candidate_number,
        "registered_subjects": list(candidate.registered_subjects or []),
        "lab_practical_complete": candidate.lab_practical_complete,
        "mock_avg": None if candidate.mock_avg is None else float(candidate.mock_avg),
        "exam_fee_status": candidate.exam_fee_status,
        "documents_complete": candidate.documents_complete,
        "missing_document_label": candidate.missing_document_label,
        "readiness_status": candidate.readiness_status,
        "notes": candidate.notes,
    }

    if "candidate_number" in payload:
        candidate.candidate_number = str(payload["candidate_number"] or "").strip()[:32]
    if "registered_subjects" in payload:
        candidate.registered_subjects = _validate_subjects(payload["registered_subjects"])
    if "lab_practical_complete" in payload:
        candidate.lab_practical_complete = _validate_bool(
            payload["lab_practical_complete"], "lab_practical_complete"
        )
    if "mock_avg" in payload:
        candidate.mock_avg = _validate_mock_avg(payload["mock_avg"])
    if "documents_complete" in payload:
        candidate.documents_complete = _validate_bool(
            payload["documents_complete"], "documents_complete"
        )
    if "missing_document_label" in payload:
        candidate.missing_document_label = str(payload["missing_document_label"] or "").strip()[:120]
    if candidate.documents_complete:
        candidate.missing_document_label = ""
    if "notes" in payload:
        candidate.notes = str(payload["notes"] or "").strip()
    if "exam_fee_status" in payload:
        candidate.exam_fee_status = _validate_fee_status(payload["exam_fee_status"])

    config = _config()
    apply_readiness(candidate, pass_threshold=config.pass_threshold)

    after = {
        "candidate_number": candidate.candidate_number,
        "registered_subjects": list(candidate.registered_subjects or []),
        "lab_practical_complete": candidate.lab_practical_complete,
        "mock_avg": None if candidate.mock_avg is None else float(candidate.mock_avg),
        "exam_fee_status": candidate.exam_fee_status,
        "documents_complete": candidate.documents_complete,
        "missing_document_label": candidate.missing_document_label,
        "readiness_status": candidate.readiness_status,
        "notes": candidate.notes,
    }

    with transaction.atomic():
        candidate.save()
        if before != after:
            write_audit_event(
                actor=actor,
                role=_actor_role(memberships),
                campus_id=student.campus_id,
                app_scope="demo",
                module="waec",
                entity_type="waec_candidate",
                entity_id=candidate.pk,
                action="update",
                before_json=before,
                after_json=after,
            )

    return _serialize_one(candidate, memberships)


def delete_candidate(candidate_id, memberships, actor):
    roles = _roles(memberships)
    if not (roles & ACADEMIC_WRITE_ROLES):
        raise PermissionDenied("Only Principal or Vice Principal for Instruction can remove WAEC candidates.")
    candidate = _load_visible_candidate(candidate_id, memberships, actor)
    student = candidate.student
    if not campus_matches(memberships, ACADEMIC_WRITE_ROLES, student.campus_id):
        raise PermissionDenied("You do not have access to this campus.")

    config = SchoolConfig.objects.only("academic_year_id").first()
    current_year_id = None if config is None else config.academic_year_id

    with transaction.atomic():
        deleted_pk = candidate.pk
        snapshot = {
            "student_id": str(student.pk),
            "exam_level": candidate.exam_level,
            "academic_year_id": str(candidate.academic_year_id),
        }
        candidate.delete()
        still_active = (
            WaecCandidate.objects.filter(student=student, academic_year_id=current_year_id).exists()
            if current_year_id
            else WaecCandidate.objects.filter(student=student).exists()
        )
        if not still_active and student.is_waec_candidate:
            student.is_waec_candidate = False
            student.save(update_fields=["is_waec_candidate", "updated_at"])
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships),
            campus_id=student.campus_id,
            app_scope="demo",
            module="waec",
            entity_type="waec_candidate",
            entity_id=deleted_pk,
            action="delete",
            before_json=snapshot,
        )


def sync_candidates(payload, memberships, actor):
    roles = _roles(memberships)
    if not (roles & ACADEMIC_WRITE_ROLES):
        raise PermissionDenied("Only Principal or Vice Principal for Instruction can sync WAEC candidates.")

    config = _config()
    year = _resolve_year(None, config)
    students_qs = (
        Student.objects.filter(
            status__in=ROSTER_STATUSES,
            current_classroom__grade_level__name__in=list(WAEC_GRADE_NAMES.keys()),
        )
        .select_related("campus", "current_classroom__grade_level")
        .order_by("student_code")
    )

    granted = [m for m in memberships if m.role in ACADEMIC_WRITE_ROLES]
    if not any(m.campus_id is None for m in granted):
        campus_ids = [m.campus_id for m in granted if m.campus_id is not None]
        students_qs = students_qs.filter(campus_id__in=campus_ids)

    raw_campus = (payload or {}).get("campus_id")
    campus_id = None
    if raw_campus:
        campus_id = _parse_uuid(raw_campus, "campus_id")
        if not Campus.objects.filter(pk=campus_id).exists():
            raise NotFound("Campus not found.")
        if not campus_matches(memberships, ACADEMIC_WRITE_ROLES, campus_id):
            raise PermissionDenied("You do not have access to this campus.")
        students_qs = students_qs.filter(campus_id=campus_id)

    students = list(students_qs)
    if not students:
        return {"created": 0, "updated": 0, "academic_year_id": str(year.pk)}

    student_ids = [row.pk for row in students]
    classroom_ids = {row.current_classroom_id for row in students if row.current_classroom_id}
    subjects_by_room = {}
    for room_id, subject_name in (
        ClassSubjectAssignment.objects.filter(classroom_id__in=classroom_ids)
        .select_related("subject")
        .order_by("subject__sort_order", "subject__name")
        .values_list("classroom_id", "subject__name")
    ):
        subjects_by_room.setdefault(room_id, []).append(subject_name)

    invoices_by_student = {}
    for inv in (
        StudentInvoice.objects.filter(
            student_id__in=student_ids,
            academic_year=year,
            status__in=ACTIVE_INVOICE,
        )
        .order_by("-created_at")
    ):
        invoices_by_student.setdefault(inv.student_id, []).append(inv)

    existing_by_student = {
        row.student_id: row
        for row in WaecCandidate.objects.filter(academic_year=year, student_id__in=student_ids)
    }

    to_create = []
    to_update = []
    flag_student_ids = []

    for student in students:
        grade_name = student.current_classroom.grade_level.name
        expected_level = WAEC_GRADE_NAMES[grade_name]
        if not student.is_waec_candidate:
            flag_student_ids.append(student.pk)
        existing = existing_by_student.get(student.pk)
        if existing is not None:
            if existing.exam_level != expected_level:
                existing.exam_level = expected_level
                apply_readiness(existing, pass_threshold=config.pass_threshold)
                to_update.append(existing)
            continue

        inv_list = invoices_by_student.get(student.pk, [])
        if not inv_list:
            fee_status = WaecCandidate.FeeStatus.UNPAID
        elif all(row.status == StudentInvoice.Status.PAID for row in inv_list):
            fee_status = WaecCandidate.FeeStatus.PAID
        elif any(
            row.status in {StudentInvoice.Status.PARTIAL, StudentInvoice.Status.PAID}
            for row in inv_list
        ):
            fee_status = WaecCandidate.FeeStatus.PARTIAL
        else:
            fee_status = WaecCandidate.FeeStatus.UNPAID

        subjects = list(subjects_by_room.get(student.current_classroom_id) or DEFAULT_SUBJECTS)
        candidate = WaecCandidate(
            student=student,
            academic_year=year,
            exam_level=expected_level,
            candidate_number="",
            registered_subjects=subjects,
            lab_practical_complete=False,
            mock_avg=None,
            exam_fee_status=fee_status,
            documents_complete=True,
            missing_document_label="",
        )
        apply_readiness(candidate, pass_threshold=config.pass_threshold)
        to_create.append(candidate)

    with transaction.atomic():
        if to_create:
            WaecCandidate.objects.bulk_create(to_create, batch_size=400)
        if to_update:
            WaecCandidate.objects.bulk_update(
                to_update,
                ["exam_level", "readiness_status"],
                batch_size=400,
            )
        if flag_student_ids:
            Student.objects.filter(pk__in=flag_student_ids).update(is_waec_candidate=True)
        if to_create or to_update:
            write_audit_event(
                actor=actor,
                role=_actor_role(memberships),
                campus_id=campus_id,
                app_scope="demo",
                module="waec",
                entity_type="waec_candidate",
                entity_id=year.pk,
                action="sync",
                after_json={"created": len(to_create), "updated": len(to_update)},
            )

    return {
        "created": len(to_create),
        "updated": len(to_update),
        "academic_year_id": str(year.pk),
    }


def sync_fee_status(student, fee_status, *, academic_year=None, actor=None):
    """Sync exam_fee_status from Finance/Tuition invoices and recompute readiness."""
    config = SchoolConfig.objects.select_related("academic_year").first()
    year = academic_year or (None if config is None else config.academic_year)
    if year is None:
        return None
    candidate = WaecCandidate.objects.filter(student=student, academic_year=year).first()
    if candidate is None:
        return None
    validated = _validate_fee_status(fee_status)
    if candidate.exam_fee_status == validated:
        return candidate
    before_fee = candidate.exam_fee_status
    before_readiness = candidate.readiness_status
    candidate.exam_fee_status = validated
    apply_readiness(
        candidate,
        pass_threshold=None if config is None else config.pass_threshold,
    )
    candidate.save(update_fields=["exam_fee_status", "readiness_status", "updated_at"])
    if actor is not None:
        write_audit_event(
            actor=actor,
            role="system",
            campus_id=student.campus_id,
            app_scope="demo",
            module="waec",
            entity_type="waec_candidate",
            entity_id=candidate.pk,
            action="fee_sync",
            before_json={"exam_fee_status": before_fee, "readiness_status": before_readiness},
            after_json={
                "exam_fee_status": candidate.exam_fee_status,
                "readiness_status": candidate.readiness_status,
            },
        )
    return candidate
