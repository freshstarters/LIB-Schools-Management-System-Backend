"""Student directory, welfare, authorized pickup, and conduct notes."""

from datetime import date

from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.exceptions import PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.phone import InvalidLiberianPhone, normalize_liberian_phone
from core.integrations.storage import photo_url
from core.models import InviteToken, RoleMembership, User
from core.service.auth import DOOR_DEMO
from core.service.onboarding import issue_invite
from demo.models import (
    AuthorizedPickup,
    Campus,
    Classroom,
    ConductNote,
    ExamClearance,
    GuardianProfile,
    LibraryLoan,
    SchoolConfig,
    Student,
    StudentBusAssignment,
    StudentGuardianLink,
    StudentWelfare,
    TermSummary,
)
from demo.service.timetable_service import classrooms_for_actor, monrovia_today
from demo.service.transport_service import (
    current_academic_year,
    release_student_current_bus_assignment,
    student_bus_summary_payload,
)

STATUS_LABEL = {choice[0]: choice[1] for choice in Student.Status.choices}
GENDER_LABEL = {choice[0]: choice[1] for choice in Student.Gender.choices}
NOTE_TYPE_LABEL = {choice[0]: choice[1] for choice in ConductNote.NoteType.choices}
SEVERITY_LABEL = {choice[0]: choice[1] for choice in ConductNote.Severity.choices}

DEFAULT_LIST_STATUSES = frozenset(
    {
        Student.Status.ACTIVE,
        Student.Status.HONOR_ROLL,
        Student.Status.AT_RISK,
    }
)

OFFICE_ROLES = frozenset(
    {
        RoleMembership.Role.PRINCIPAL,
        RoleMembership.Role.REGISTRAR,
    }
)
READ_ROLES = frozenset(
    {
        RoleMembership.Role.PRINCIPAL,
        RoleMembership.Role.VICE_PRINCIPAL_INSTRUCTION,
        RoleMembership.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS,
        RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION,
        RoleMembership.Role.REGISTRAR,
        RoleMembership.Role.BUSINESS_MANAGER,
        RoleMembership.Role.TEACHER,
        RoleMembership.Role.SUPPORT_STAFF,
    }
)


def allocate_student_code(*, year=None):
    """Return the next GI-YYYY-NNNN code for the Monrovia calendar year."""
    year = year or timezone.localdate().year
    prefix = f"GI-{year}-"
    with transaction.atomic():
        latest = (
            Student.objects.select_for_update()
            .filter(student_code__startswith=prefix)
            .order_by("-student_code")
            .values_list("student_code", flat=True)
            .first()
        )
        next_number = 1
        if latest:
            try:
                next_number = int(latest.rsplit("-", 1)[-1]) + 1
            except ValueError:
                next_number = 1
        if next_number > 9999:
            _invalid("student_code", "Student ID sequence for this year is exhausted.")
        return f"{prefix}{next_number:04d}"


def _lrd_balance(student):
    from demo.service.finance_read import balance_lrd

    return balance_lrd(student)


def _exam_clearance(student):
    from demo.models import SchoolConfig
    from demo.service.finance_read import clearance_label

    config = SchoolConfig.objects.only("active_marking_period_id").first()
    period_id = None if config is None else config.active_marking_period_id
    return clearance_label(student, period_id)


def students_for_actor(memberships):
    roles = {row.role for row in memberships}
    from demo.service.finance_read import clearance_prefetch, invoice_prefetch

    year = current_academic_year()
    bus_queryset = (
        StudentBusAssignment.objects.filter(academic_year=year)
        .select_related(
            "route__campus",
            "stop",
            "academic_year",
            "over_capacity_approved_by",
        )
        if year is not None
        else StudentBusAssignment.objects.none()
    )

    query = Student.objects.select_related(
        "campus",
        "current_classroom__grade_level__division",
        "current_classroom__department",
        "current_classroom__homeroom_teacher",
        "last_homeroom_teacher",
        "welfare",
        "user",
    ).prefetch_related(
        Prefetch(
            "guardian_links",
            queryset=StudentGuardianLink.objects.filter(is_primary=True).select_related(
                "guardian"
            ),
            to_attr="primary_links",
        ),
        invoice_prefetch(),
        clearance_prefetch(),
        Prefetch(
            "term_summaries",
            queryset=TermSummary.objects.select_related("classroom").order_by("-updated_at"),
            to_attr="prefetched_term_summaries",
        ),
        Prefetch(
            "library_loans",
            queryset=LibraryLoan.objects.filter(
                status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE)
            ).only("id", "borrower_student_id", "status"),
            to_attr="prefetched_active_loans",
        ),
        Prefetch(
            "bus_assignments",
            queryset=bus_queryset,
            to_attr="prefetched_bus_assignments",
        ),
    )
    office = frozenset(
        {
            RoleMembership.Role.PRINCIPAL,
            RoleMembership.Role.VICE_PRINCIPAL_INSTRUCTION,
            RoleMembership.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS,
            RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION,
            RoleMembership.Role.REGISTRAR,
            RoleMembership.Role.BUSINESS_MANAGER,
            RoleMembership.Role.SUPPORT_STAFF,
        }
    )
    if roles.intersection(office):
        campus_ids = [
            row.campus_id
            for row in memberships
            if row.role in office and row.campus_id is not None
        ]
        school_wide = any(
            row.campus_id is None and row.role in office for row in memberships
        )
        if school_wide or not campus_ids:
            return query
        return query.filter(campus_id__in=campus_ids)
    if RoleMembership.Role.TEACHER in roles:
        allowed = classrooms_for_actor(memberships)
        return query.filter(current_classroom__in=allowed)
    return Student.objects.none()


def filtered_students(memberships, params):
    from demo.service.library_service import sync_overdue_loans

    sync_overdue_loans()
    query = students_for_actor(memberships)
    status_raw = (params.get("status") or "").strip().lower()
    if status_raw in ("", "all"):
        query = query.filter(status__in=DEFAULT_LIST_STATUSES)
    elif status_raw in ("waec_candidate", "waec"):
        query = query.filter(is_waec_candidate=True).exclude(
            status__in={Student.Status.WITHDRAWN, Student.Status.GRADUATED}
        )
    elif status_raw in STATUS_LABEL:
        query = query.filter(status=status_raw)
    else:
        _invalid("status", "Unknown status filter.")

    campus = (params.get("campus") or "").strip()
    if campus:
        query = query.filter(campus_id=campus)

    catchment = (params.get("catchment") or "").strip()
    if catchment:
        if catchment.lower() in {"unspecified", "none", "blank"}:
            query = query.filter(Q(catchment_zone="") | Q(catchment_zone__isnull=True))
        else:
            query = query.filter(catchment_zone__iexact=catchment)

    division = (params.get("division") or "").strip()
    if division:
        query = query.filter(
            Q(current_classroom__grade_level__division_id=division)
            | Q(current_classroom__grade_level__division__name__iexact=division)
            | Q(current_classroom__grade_level__division__code__iexact=division)
        )

    classroom = (params.get("classroom") or "").strip()
    if classroom:
        query = query.filter(current_classroom_id=classroom)

    grade = (params.get("grade") or "").strip()
    if grade:
        query = query.filter(current_classroom__grade_level_id=grade)

    q = (params.get("q") or "").strip()
    if q:
        query = query.filter(
            Q(full_name__icontains=q) | Q(student_code__icontains=q)
        )
    return query.distinct()


def list_summary(queryset):
    """Counts for the default-visible roster universe of the same filters.

    Summary ignores pagination but uses the filtered queryset before page slice.
    For cards, recompute against Active/Honor Roll/At Risk (+ WAEC flag) of the
    actor-visible set matching non-status filters.
    """
    base = queryset.model.objects.filter(pk__in=queryset.values("pk"))
    default_visible = base.filter(status__in=DEFAULT_LIST_STATUSES)
    config = SchoolConfig.objects.only("academic_year_id", "active_marking_period_id").first()
    year_id = config.academic_year_id if config else None
    period_id = config.active_marking_period_id if config else None

    honor_q = Q(status=Student.Status.HONOR_ROLL)
    at_risk_q = Q(status=Student.Status.AT_RISK)
    if year_id:
        honor_q |= Q(
            term_summaries__standing=TermSummary.Standing.HONOR_ROLL,
            term_summaries__classroom__academic_year_id=year_id,
        )
        at_risk_q |= Q(
            term_summaries__standing=TermSummary.Standing.FAIL,
            term_summaries__classroom__academic_year_id=year_id,
        )
    else:
        honor_q |= Q(term_summaries__standing=TermSummary.Standing.HONOR_ROLL)
        at_risk_q |= Q(term_summaries__standing=TermSummary.Standing.FAIL)

    exam_cleared = 0
    if period_id:
        exam_cleared = (
            default_visible.filter(
                exam_clearances__marking_period_id=period_id,
                exam_clearances__status=ExamClearance.Status.CLEARED,
            )
            .distinct()
            .count()
        )
    else:
        exam_cleared = (
            default_visible.filter(exam_clearances__status=ExamClearance.Status.CLEARED)
            .distinct()
            .count()
        )

    return {
        "total": default_visible.count(),
        "at_risk": default_visible.filter(at_risk_q).distinct().count(),
        "waec_candidates": default_visible.filter(is_waec_candidate=True).count(),
        "honor_roll": default_visible.filter(honor_q).distinct().count(),
        "exam_cleared": exam_cleared,
    }


def get_student(memberships, student_id):
    from demo.service.library_service import sync_overdue_loans

    sync_overdue_loans()
    return students_for_actor(memberships).filter(pk=student_id).first()


def enroll_student(payload, *, photo=None, memberships=None, actor=None):
    full_name = _required_text(payload.get("full_name"), "full_name")
    campus = _campus(payload.get("campus_id"))
    classroom = _classroom(payload.get("classroom_id"))
    if classroom.campus_id != campus.id:
        _invalid("classroom_id", "Classroom must belong to the selected campus.")
    dob = _date(payload.get("date_of_birth"), "date_of_birth")
    gender = _gender(payload.get("gender"))
    catchment = _text(payload.get("catchment_zone"), "catchment_zone")
    status = _status(payload.get("status"), default=Student.Status.ACTIVE)
    waec = _bool(payload.get("is_waec_candidate"), default=False)
    waec = _waec_for_classroom(classroom, waec)

    with transaction.atomic():
        student = Student.objects.create(
            student_code=allocate_student_code(),
            full_name=full_name,
            phone=_optional_phone(payload.get("phone"), "phone"),
            email=_optional_email(payload.get("email"), "email"),
            campus=campus,
            current_classroom=classroom,
            status=status,
            is_waec_candidate=waec,
            date_of_birth=dob,
            gender=gender,
            catchment_zone=catchment,
        )
        if photo is not None:
            student.photo = photo
            student.save(update_fields=["photo", "updated_at"])
        StudentWelfare.objects.create(student=student)
        if "primary_guardian_id" in payload:
            assign_primary_guardian(student, payload.get("primary_guardian_id"))
        from demo.service.grading_service import on_student_classroom_change

        on_student_classroom_change(
            student,
            None,
            classroom,
            actor=actor,
            memberships=memberships or [],
        )
    return student_payload(student)


def update_student(student, payload, *, photo=None, memberships=None, actor=None):
    roles = {row.role for row in (memberships or [])}
    if not roles.intersection(OFFICE_ROLES):
        raise PermissionDenied()

    old_classroom = student.current_classroom
    old_campus_id = student.campus_id
    classroom_changed = False
    withdrew = False

    if "full_name" in payload:
        student.full_name = _required_text(payload.get("full_name"), "full_name")
    if "campus_id" in payload or "classroom_id" in payload:
        campus = _campus(payload.get("campus_id", student.campus_id))
        classroom_raw = payload.get("classroom_id", student.current_classroom_id)
        classroom = _classroom(classroom_raw) if classroom_raw not in (None, "") else None
        if classroom is not None and classroom.campus_id != campus.id:
            _invalid("classroom_id", "Classroom must belong to the selected campus.")
        student.campus = campus
        student.current_classroom = classroom
        classroom_changed = (old_classroom.pk if old_classroom else None) != (
            classroom.pk if classroom else None
        )
    if "date_of_birth" in payload:
        student.date_of_birth = _date(payload.get("date_of_birth"), "date_of_birth")
    if "gender" in payload:
        student.gender = _gender(payload.get("gender"))
    if "phone" in payload:
        student.phone = _optional_phone(payload.get("phone"), "phone")
    if "email" in payload:
        student.email = _optional_email(payload.get("email"), "email")
    if "catchment_zone" in payload:
        student.catchment_zone = _text(payload.get("catchment_zone"), "catchment_zone")
    if "status" in payload:
        new_status = _status(payload.get("status"))
        if new_status == Student.Status.WITHDRAWN and student.status != Student.Status.WITHDRAWN:
            _apply_withdraw(student)
            withdrew = True
            classroom_changed = True
        else:
            student.status = new_status
            if new_status == Student.Status.GRADUATED:
                student.is_waec_candidate = False
    if "is_waec_candidate" in payload:
        student.is_waec_candidate = _waec_for_classroom(
            student.current_classroom,
            _bool(payload.get("is_waec_candidate"), default=False),
        )
    else:
        student.is_waec_candidate = _waec_for_classroom(
            student.current_classroom,
            student.is_waec_candidate,
        )

    if photo is not None:
        student.photo = photo
    student.save()
    if student.user_id:
        from core.service.accounts import sync_user_contacts

        sync_user_contacts(
            student.user,
            email=student.email or None,
            phone=student.phone or None,
            login_alias=student.student_code,
        )
    if "primary_guardian_id" in payload:
        assign_primary_guardian(student, payload.get("primary_guardian_id"))
    if withdrew:
        release_student_current_bus_assignment(
            student,
            reason="student withdrawn",
            actor=actor,
            memberships=memberships,
        )
    elif student.campus_id != old_campus_id:
        release_student_current_bus_assignment(
            student,
            reason="campus transfer",
            actor=actor,
            memberships=memberships,
        )
    if classroom_changed:
        from demo.service.grading_service import (
            on_student_classroom_change,
            on_student_withdrawn,
        )

        if withdrew:
            on_student_withdrawn(
                student,
                old_classroom,
                actor=actor,
                memberships=memberships or [],
            )
        else:
            on_student_classroom_change(
                student,
                old_classroom,
                student.current_classroom,
                actor=actor,
                memberships=memberships or [],
            )
    return student_payload(student)


def assign_primary_guardian(student, raw):
    if raw in (None, ""):
        StudentGuardianLink.objects.filter(student=student, is_primary=True).update(
            is_primary=False
        )
        if hasattr(student, "primary_links"):
            delattr(student, "primary_links")
        return
    guardian = GuardianProfile.objects.filter(pk=raw).first()
    if guardian is None:
        _invalid("primary_guardian_id", "Guardian was not found.")
    if guardian.status == GuardianProfile.Status.INACTIVE:
        _invalid("primary_guardian_id", "Cannot set an inactive guardian as primary.")
    with transaction.atomic():
        StudentGuardianLink.objects.filter(student=student, is_primary=True).exclude(
            guardian=guardian
        ).update(is_primary=False)
        link = StudentGuardianLink.objects.filter(
            student=student,
            guardian=guardian,
        ).first()
        if link is None:
            StudentGuardianLink.objects.create(
                student=student,
                guardian=guardian,
                relationship=StudentGuardianLink.Relationship.GUARDIAN,
                is_primary=True,
            )
        elif not link.is_primary:
            link.is_primary = True
            link.save(update_fields=["is_primary", "updated_at"])
    if hasattr(student, "primary_links"):
        delattr(student, "primary_links")


def _primary_link(student):
    cached = getattr(student, "primary_links", None)
    if cached is not None:
        return cached[0] if cached else None
    return (
        student.guardian_links.filter(is_primary=True)
        .select_related("guardian")
        .first()
    )


def _primary_guardian_payload(student):
    link = _primary_link(student)
    if link is None:
        return None
    guardian = link.guardian
    return {
        "id": str(guardian.pk),
        "full_name": guardian.full_name,
        "phone": guardian.phone,
    }


def withdraw_student(student, *, actor=None, memberships=None):
    old_classroom = student.current_classroom
    _apply_withdraw(student)
    student.save()
    from demo.service.grading_service import on_student_withdrawn

    on_student_withdrawn(
        student,
        old_classroom,
        actor=actor,
        memberships=memberships or [],
    )
    release_student_current_bus_assignment(
        student,
        reason="student withdrawn",
        actor=actor,
        memberships=memberships,
    )
    return student_payload(student)


def send_student_invite(*, actor, student):
    _assert_portal_student(student)
    if not student.email:
        _invalid("email", "Email is required to send an invite.")
    if student.user_id and student.user and student.user.has_usable_password():
        raise EnvelopeError(
            400,
            "account_exists",
            "This student already has a password. Send a reset instead.",
        )
    result = issue_invite(
        actor=actor,
        door=DOOR_DEMO,
        school=None,
        email=student.email,
        role=RoleMembership.Role.STUDENT,
        display_name=student.full_name,
        phone=student.phone or None,
    )
    user = User.objects.filter(pk=result["user_id"]).first()
    if user is not None:
        user.login_alias = student.student_code.lower()
        user.save(update_fields=["login_alias"])
        if student.user_id != user.pk:
            student.user = user
            student.save(update_fields=["user", "updated_at"])
    return student_payload(student)


def open_student_account(*, actor, student, password):
    _assert_portal_student(student)
    if (
        student.user_id
        and student.user
        and student.user.is_active
        and student.user.has_usable_password()
    ):
        raise EnvelopeError(400, "account_exists", "This student already has a login.")
    now = timezone.now()
    if student.user_id and InviteToken.objects.filter(
        user=student.user,
        used_at__isnull=True,
        expires_at__gt=now,
    ).exists():
        raise EnvelopeError(
            400,
            "invite_pending",
            "An invite is already pending. Revoke it before setting a password.",
        )
    from core.service.accounts import open_direct_account, set_office_password

    if student.user_id:
        set_office_password(actor=actor, target=student.user, password=password)
        student.user.login_alias = student.student_code.lower()
        if student.email:
            student.user.email = student.email.lower()
        if student.phone:
            student.user.phone = normalize_liberian_phone(student.phone)
        student.user.save()
        return student_payload(student)
    user = open_direct_account(
        actor=actor,
        door=DOOR_DEMO,
        school=None,
        role=RoleMembership.Role.STUDENT,
        password=password,
        display_name=student.full_name,
        email=student.email or None,
        phone=student.phone or None,
        login_alias=student.student_code,
    )
    student.user = user
    student.save(update_fields=["user", "updated_at"])
    return student_payload(student)


def reset_student_password(*, actor, student, password=None, mode="password"):
    if not student.user_id:
        raise EnvelopeError(400, "no_account", "Open an account before resetting.")
    from core.service.accounts import set_office_password, staff_send_reset_link

    if mode == "link":
        return staff_send_reset_link(
            actor=actor,
            target=student.user,
            door=DOOR_DEMO,
            school=None,
        )
    set_office_password(actor=actor, target=student.user, password=password)
    return student_payload(student)


def get_welfare(student):
    welfare, _created = StudentWelfare.objects.get_or_create(student=student)
    return welfare_payload(welfare)


def save_welfare(student, payload, *, actor, memberships):
    _assert_welfare_writer(student, actor, memberships)
    welfare, _created = StudentWelfare.objects.get_or_create(student=student)
    if "allergies" in payload:
        welfare.allergies = _text(payload.get("allergies"), "allergies")
    if "medical_notes" in payload:
        welfare.medical_notes = _text(payload.get("medical_notes"), "medical_notes")
    if "blood_group" in payload:
        welfare.blood_group = _text(payload.get("blood_group"), "blood_group", max_length=8)
    if "emergency_contact" in payload:
        raw = payload.get("emergency_contact")
        if raw in (None, ""):
            welfare.emergency_contact = ""
        else:
            welfare.emergency_contact = _phone(raw, "emergency_contact")
    welfare.save()
    return welfare_payload(welfare)


def list_pickups(student):
    return [pickup_payload(row) for row in student.pickups.all()]


def create_pickup(student, payload, *, actor, memberships):
    _assert_welfare_writer(student, actor, memberships)
    pickup = AuthorizedPickup.objects.create(
        student=student,
        name=_required_text(payload.get("name"), "name"),
        relationship=_required_text(payload.get("relationship"), "relationship"),
        phone=_phone(payload.get("phone"), "phone"),
        id_note=_text(payload.get("id_note"), "id_note"),
    )
    return pickup_payload(pickup)


def update_pickup(student, pickup_id, payload, *, actor, memberships):
    _assert_welfare_writer(student, actor, memberships)
    pickup = student.pickups.filter(pk=pickup_id).first()
    if pickup is None:
        return None
    if "name" in payload:
        pickup.name = _required_text(payload.get("name"), "name")
    if "relationship" in payload:
        pickup.relationship = _required_text(payload.get("relationship"), "relationship")
    if "phone" in payload:
        pickup.phone = _phone(payload.get("phone"), "phone")
    if "id_note" in payload:
        pickup.id_note = _text(payload.get("id_note"), "id_note")
    pickup.save()
    return pickup_payload(pickup)


def delete_pickup(student, pickup_id, *, actor, memberships):
    _assert_welfare_writer(student, actor, memberships)
    pickup = student.pickups.filter(pk=pickup_id).first()
    if pickup is None:
        return False
    pickup.delete()
    return True


def list_conduct(student):
    rows = student.conduct_notes.select_related("author").all()
    return [conduct_payload(row) for row in rows]


def add_conduct(student, payload, *, actor, memberships):
    _assert_conduct_writer(student, actor, memberships)
    note = ConductNote.objects.create(
        student=student,
        note_type=_note_type(payload.get("note_type") or payload.get("type")),
        severity=_severity(payload.get("severity")),
        description=_required_text(payload.get("description"), "description"),
        author=actor,
    )
    return conduct_payload(note)


def _academic_yearly_avg(student):
    rows = getattr(student, "prefetched_term_summaries", None)
    if rows is None:
        qs = TermSummary.objects.filter(student=student).order_by("-updated_at")
        rows = list(qs)
    if student.current_classroom_id:
        for row in rows:
            if row.classroom_id == student.current_classroom_id and row.yearly_avg is not None:
                return float(row.yearly_avg)
    for row in rows:
        if row.yearly_avg is not None:
            return float(row.yearly_avg)
    return None


def student_payload(student):
    classroom = student.current_classroom
    grade = classroom.grade_level if classroom else None
    division = grade.division if grade else None
    return {
        "id": str(student.pk),
        "student_code": student.student_code,
        "full_name": student.full_name,
        "phone": student.phone,
        "email": student.email,
        "portal_status": portal_status(student),
        "user_id": str(student.user_id) if student.user_id else None,
        "campus_id": str(student.campus_id),
        "campus_name": student.campus.name,
        "classroom_id": str(classroom.pk) if classroom else None,
        "classroom_name": classroom.display_name if classroom else None,
        "session": classroom.session if classroom else None,
        "department_id": (
            str(classroom.department_id)
            if classroom and classroom.department_id
            else None
        ),
        "department_name": (
            classroom.department.name
            if classroom and classroom.department_id
            else None
        ),
        "division": division.name if division else None,
        "division_id": str(division.pk) if division else None,
        "grade": grade.name if grade else None,
        "grade_id": str(grade.pk) if grade else None,
        "status": student.status,
        "status_label": STATUS_LABEL.get(student.status, student.status),
        "is_waec_candidate": student.is_waec_candidate,
        "date_of_birth": student.date_of_birth.isoformat(),
        "gender": student.gender,
        "gender_label": GENDER_LABEL.get(student.gender, student.gender),
        "catchment_zone": student.catchment_zone,
        "photo_url": photo_url(student.photo),
        "primary_guardian": _primary_guardian_payload(student),
        "attendance_pct": (
            None if student.attendance_pct is None else float(student.attendance_pct)
        ),
        "yearly_avg_pct": (
            None
            if student.yearly_attendance_pct is None
            else float(student.yearly_attendance_pct)
        ),
        "academic_yearly_avg_pct": _academic_yearly_avg(student),
        "exam_clearance": _exam_clearance(student),
        "lrd_balance_lrd": _lrd_balance(student),
        **_library_loan_counts(student),
        "bus_assignment": _student_bus_assignment(student),
        "updated_at": student.updated_at.isoformat(),
    }


def _library_loan_counts(student):
    rows = getattr(student, "prefetched_active_loans", None)
    if rows is None:
        rows = list(
            LibraryLoan.objects.filter(
                borrower_student_id=student.pk,
                status__in=(LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE),
            ).only("id", "status")
        )
    active = len(rows)
    overdue = sum(1 for row in rows if row.status == LibraryLoan.Status.OVERDUE)
    return {
        "active_loans_count": active,
        "overdue_loans_count": overdue,
    }


def _student_bus_assignment(student):
    rows = getattr(student, "prefetched_bus_assignments", None)
    if rows is not None:
        return student_bus_summary_payload(rows[0] if rows else None)
    year = current_academic_year()
    if year is None:
        return None
    assignment = (
        StudentBusAssignment.objects.select_related(
            "route__campus",
            "stop",
            "academic_year",
            "over_capacity_approved_by",
        )
        .filter(student_id=student.pk, academic_year=year)
        .first()
    )
    return student_bus_summary_payload(assignment)


def welfare_payload(welfare):
    return {
        "student_id": str(welfare.student_id),
        "allergies": welfare.allergies,
        "medical_notes": welfare.medical_notes,
        "blood_group": welfare.blood_group,
        "emergency_contact": welfare.emergency_contact,
        "updated_at": welfare.updated_at.isoformat(),
    }


def pickup_payload(pickup):
    return {
        "id": str(pickup.pk),
        "student_id": str(pickup.student_id),
        "name": pickup.name,
        "relationship": pickup.relationship,
        "phone": pickup.phone,
        "id_note": pickup.id_note,
        "updated_at": pickup.updated_at.isoformat(),
    }


def conduct_payload(note):
    return {
        "id": str(note.pk),
        "student_id": str(note.student_id),
        "note_type": note.note_type,
        "note_type_label": NOTE_TYPE_LABEL.get(note.note_type, note.note_type),
        "severity": note.severity,
        "severity_label": SEVERITY_LABEL.get(note.severity, note.severity),
        "description": note.description,
        "author_id": str(note.author_id),
        "author_name": note.author.display_name or note.author.email,
        "created_at": note.created_at.isoformat(),
    }


def portal_status(student):
    if student.status in (Student.Status.WITHDRAWN, Student.Status.GRADUATED):
        return "inactive"
    user = student.user
    if user is None:
        return "not_invited"
    if user.is_active:
        return "active"
    now = timezone.now()
    if InviteToken.objects.filter(
        user=user,
        used_at__isnull=True,
        expires_at__gt=now,
    ).exists():
        return "invited"
    return "not_invited"


def _assert_portal_student(student):
    if student.status in (Student.Status.WITHDRAWN, Student.Status.GRADUATED):
        raise EnvelopeError(
            400,
            "student_inactive",
            "This student record is not active for portal access.",
        )


def _apply_withdraw(student):
    if student.current_classroom and student.current_classroom.homeroom_teacher_id:
        student.last_homeroom_teacher_id = student.current_classroom.homeroom_teacher_id
    student.current_classroom = None
    student.status = Student.Status.WITHDRAWN
    student.is_waec_candidate = False


def _assert_welfare_writer(student, actor, memberships):
    roles = {row.role for row in memberships}
    if roles.intersection(OFFICE_ROLES):
        return
    if RoleMembership.Role.TEACHER not in roles:
        raise PermissionDenied()
    if student.current_classroom and student.current_classroom.homeroom_teacher_id == actor.pk:
        return
    if student.last_homeroom_teacher_id == actor.pk:
        return
    raise PermissionDenied()


def _assert_conduct_writer(student, actor, memberships):
    roles = {row.role for row in memberships}
    if roles.intersection(OFFICE_ROLES):
        return
    if RoleMembership.Role.TEACHER not in roles:
        raise PermissionDenied()
    if student.current_classroom_id is None:
        raise PermissionDenied()
    allowed = classrooms_for_actor(memberships).filter(pk=student.current_classroom_id)
    if not allowed.exists():
        raise PermissionDenied()


def _waec_for_classroom(classroom, wanted):
    if not wanted:
        return False
    if classroom is None:
        return False
    number = _grade_number(classroom.grade_level.name)
    if number not in (9, 12):
        return False
    return True


def _grade_number(name):
    if not name:
        return None
    parts = str(name).split()
    if len(parts) >= 2 and parts[0].lower() == "grade":
        try:
            return int(parts[1])
        except ValueError:
            return None
    return None


def _campus(raw):
    campus = Campus.objects.filter(pk=raw).first()
    if campus is None:
        _invalid("campus_id", "Campus was not found.")
    return campus


def _classroom(raw):
    classroom = (
        Classroom.objects.select_related("campus", "grade_level__division", "homeroom_teacher")
        .filter(pk=raw)
        .first()
    )
    if classroom is None:
        _invalid("classroom_id", "Classroom was not found.")
    return classroom


def _status(raw, default=None):
    if raw in (None, "") and default is not None:
        return default
    value = str(raw or "").strip().lower().replace(" ", "_")
    aliases = {
        "active": Student.Status.ACTIVE,
        "honor_roll": Student.Status.HONOR_ROLL,
        "at_risk": Student.Status.AT_RISK,
        "withdrawn": Student.Status.WITHDRAWN,
        "graduated": Student.Status.GRADUATED,
    }
    if value not in aliases:
        _invalid("status", "Unknown status.")
    return aliases[value]


def _gender(raw):
    value = str(raw or "").strip().lower()
    if value in (Student.Gender.FEMALE, "f"):
        return Student.Gender.FEMALE
    if value in (Student.Gender.MALE, "m"):
        return Student.Gender.MALE
    _invalid("gender", "Gender must be female or male.")


def _note_type(raw):
    value = str(raw or "").strip().lower().replace(" ", "_")
    aliases = {
        "merit": ConductNote.NoteType.MERIT,
        "incident": ConductNote.NoteType.INCIDENT,
        "homeroom_note": ConductNote.NoteType.HOMEROOM_NOTE,
        "homeroom": ConductNote.NoteType.HOMEROOM_NOTE,
        "note": ConductNote.NoteType.HOMEROOM_NOTE,
    }
    if value not in aliases:
        _invalid("note_type", "Unknown conduct note type.")
    return aliases[value]


def _severity(raw):
    value = str(raw or "").strip().lower()
    if value not in SEVERITY_LABEL:
        _invalid("severity", "Severity must be low, medium, or high.")
    return value


def _date(raw, field):
    if isinstance(raw, date):
        return raw
    parsed = parse_date(str(raw or "").strip())
    if parsed is None:
        _invalid(field, "Enter a valid date.")
    return parsed


def _phone(raw, field):
    try:
        return normalize_liberian_phone(str(raw or ""))
    except InvalidLiberianPhone as exc:
        raise ValidationError({field: [str(exc)]}) from exc


def _optional_email(raw, field):
    if raw in (None, ""):
        return ""
    value = _text(raw, field, max_length=254).lower()
    if value and "@" not in value:
        _invalid(field, "Enter a valid email.")
    return value


def _optional_phone(raw, field):
    if raw in (None, ""):
        return ""
    try:
        return normalize_liberian_phone(str(raw))
    except InvalidLiberianPhone as exc:
        raise ValidationError({field: [str(exc)]}) from exc


def _bool(raw, default=False):
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        return raw
    value = str(raw).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def _required_text(raw, field, *, max_length=200):
    value = _text(raw, field, max_length=max_length)
    if not value:
        _invalid(field, "This field is required.")
    return value


def _text(raw, field, *, max_length=2000):
    if raw is None:
        return ""
    value = str(raw).strip()
    if len(value) > max_length:
        _invalid(field, f"Must be at most {max_length} characters.")
    return value


def _invalid(field, message):
    raise ValidationError({field: [message]})
