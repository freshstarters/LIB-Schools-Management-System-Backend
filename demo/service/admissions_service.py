"""Admissions pipeline service: 5-stage Kanban, archive statuses, and atomic enrollment."""

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import BUSINESS_MANAGER, PRINCIPAL, REGISTRAR
from core.helpers.phone import InvalidLiberianPhone, normalize_liberian_phone
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    AdmissionApplicant,
    Campus,
    Classroom,
    GradeLevel,
    GuardianProfile,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
)
from demo.service.attendance_service import ROSTER_STATUSES
from demo.service.student_service import allocate_student_code

READ_ROLES = frozenset({PRINCIPAL, REGISTRAR, BUSINESS_MANAGER})
WRITE_ROLES = frozenset({PRINCIPAL, REGISTRAR})

ACTIVE_STAGES = (
    AdmissionApplicant.Stage.INQUIRY,
    AdmissionApplicant.Stage.APPLICATION,
    AdmissionApplicant.Stage.PLACEMENT_TEST,
    AdmissionApplicant.Stage.ACCEPTED,
    AdmissionApplicant.Stage.ENROLLED,
)
ARCHIVED_STAGES = (
    AdmissionApplicant.Stage.WAITLISTED,
    AdmissionApplicant.Stage.DECLINED,
)
ALL_STAGES = set(AdmissionApplicant.Stage.values)
STAGE_LABEL = dict(AdmissionApplicant.Stage.choices)
GENDER_LABEL = dict(AdmissionApplicant.Gender.choices)

DIVISION_FEE_DEFAULTS = {
    "ece": (Decimal("145000.00"), Decimal("15000.00")),
    "elementary": (Decimal("177000.00"), Decimal("15000.00")),
    "junior-high": (Decimal("205000.00"), Decimal("18000.00")),
    "senior-high": (Decimal("235000.00"), Decimal("20000.00")),
}
DEFAULT_FEES = (Decimal("177000.00"), Decimal("15000.00"))


def _roles(memberships):
    return {row.role for row in memberships}


def _actor_role(memberships):
    for role in (PRINCIPAL, REGISTRAR, BUSINESS_MANAGER):
        if role in _roles(memberships):
            return role
    return ""


def _actor_name(actor):
    if actor is None:
        return "System"
    return (getattr(actor, "display_name", None) or getattr(actor, "email", "") or "Staff").strip()


def _assert_read(memberships):
    if not _roles(memberships).intersection(READ_ROLES):
        raise PermissionDenied()


def _assert_write(memberships):
    if not _roles(memberships).intersection(WRITE_ROLES):
        raise PermissionDenied()


def _campus_ids_for(memberships, allowed_roles):
    school_wide = any(
        row.campus_id is None and row.role in allowed_roles for row in memberships
    )
    if school_wide:
        return None
    campus_ids = [
        row.campus_id
        for row in memberships
        if row.role in allowed_roles and row.campus_id is not None
    ]
    return campus_ids or None


def _applicants_for_actor(memberships, *, allowed_roles=READ_ROLES):
    query = AdmissionApplicant.objects.select_related(
        "target_campus",
        "target_grade__division",
        "converted_student__current_classroom__grade_level",
        "converted_student__current_classroom__department",
    )
    campus_ids = _campus_ids_for(memberships, allowed_roles)
    if campus_ids is not None:
        query = query.filter(target_campus_id__in=campus_ids)
    return query


def _assert_campus_access(memberships, campus_id, allowed_roles=WRITE_ROLES):
    campus_ids = _campus_ids_for(memberships, allowed_roles)
    if campus_ids is not None and campus_id not in campus_ids:
        raise PermissionDenied("You do not have access to this campus.")


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _required_text(value, field, *, max_length=160):
    text = str(value or "").strip()
    if not text:
        _invalid(field, "This field is required.")
    if len(text) > max_length:
        _invalid(field, f"Must be at most {max_length} characters.")
    return text


def _optional_text(value, field, *, max_length=2000):
    text = str(value or "").strip()
    if len(text) > max_length:
        _invalid(field, f"Must be at most {max_length} characters.")
    return text


def _parse_dob(value):
    text = str(value or "").strip()
    parsed = parse_date(text) if text else None
    if parsed is None:
        _invalid("date_of_birth", "Enter a valid YYYY-MM-DD date.")
    if parsed > timezone.localdate():
        _invalid("date_of_birth", "Date of birth cannot be in the future.")
    return parsed


def _parse_gender(value):
    gender = str(value or "").strip().lower()
    if gender not in {AdmissionApplicant.Gender.FEMALE, AdmissionApplicant.Gender.MALE}:
        _invalid("gender", "Select Female or Male.")
    return gender


def _parse_phone(value):
    try:
        return normalize_liberian_phone(str(value or "").strip())
    except InvalidLiberianPhone as exc:
        _invalid("guardian_phone", str(exc))


def _parse_score(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        score = Decimal(str(value).strip()).quantize(Decimal("0.1"))
    except (InvalidOperation, ValueError):
        _invalid("placement_test_score", "Enter a valid numeric score between 0 and 100.")
    if score < Decimal("0") or score > Decimal("100"):
        _invalid("placement_test_score", "Placement test score must be between 0 and 100.")
    return score


def _parse_money(value, field, default):
    if value is None or str(value).strip() == "":
        return default
    try:
        amount = Decimal(str(value).strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        _invalid(field, "Enter a valid LRD amount.")
    if amount < Decimal("0"):
        _invalid(field, "Amount cannot be negative.")
    return amount


def _parse_bool(value, *, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def default_enrollment_fees(
    grade_level,
    *,
    academic_year=None,
    campus=None,
    session="morning",
):
    """Return itemized defaults from active FeeSchedule or division fallback."""
    if (
        academic_year is not None
        and campus is not None
        and grade_level is not None
        and grade_level.division_id is not None
    ):
        from demo.service.finance_service import resolve_fee_schedule, schedule_itemized_dict

        schedule = resolve_fee_schedule(
            academic_year,
            campus,
            grade_level.division,
            session,
        )
        if schedule is not None:
            itemized, total_lrd = schedule_itemized_dict(schedule)
            return {
                "tuition_lrd": float(schedule.tuition_lrd),
                "registration_id_lrd": float(schedule.registration_id_lrd),
                "total_lrd": float(total_lrd),
                "_tuition": schedule.tuition_lrd,
                "_registration": schedule.registration_id_lrd,
                "_total": total_lrd,
                "_itemized": itemized,
                "_schedule": schedule,
            }

    division_code = ""
    if grade_level is not None and grade_level.division_id is not None:
        division_code = grade_level.division.code
    tuition, registration = DIVISION_FEE_DEFAULTS.get(division_code, DEFAULT_FEES)
    return {
        "tuition_lrd": float(tuition),
        "registration_id_lrd": float(registration),
        "total_lrd": float(tuition + registration),
        "_tuition": tuition,
        "_registration": registration,
        "_total": (tuition + registration).quantize(Decimal("0.01")),
        "_itemized": None,
        "_schedule": None,
    }


def _serialize_applicant(row):
    student = row.converted_student
    classroom_name = None
    if student is not None and student.current_classroom is not None:
        classroom_name = student.current_classroom.display_name
    return {
        "id": str(row.pk),
        "full_name": row.full_name,
        "date_of_birth": row.date_of_birth.isoformat(),
        "gender": row.gender,
        "gender_label": GENDER_LABEL.get(row.gender, row.gender),
        "target_campus_id": str(row.target_campus_id),
        "target_campus_name": row.target_campus.name,
        "target_grade_id": str(row.target_grade_id),
        "target_grade_name": row.target_grade.name,
        "target_division_name": (
            row.target_grade.division.name if row.target_grade.division_id else ""
        ),
        "previous_school": row.previous_school,
        "guardian_name": row.guardian_name,
        "guardian_phone": row.guardian_phone,
        "stage": row.stage,
        "stage_label": STAGE_LABEL.get(row.stage, row.stage),
        "is_archived": row.stage in ARCHIVED_STAGES,
        "placement_test_score": (
            float(row.placement_test_score) if row.placement_test_score is not None else None
        ),
        "notes": row.notes,
        "converted_student_id": str(student.pk) if student is not None else None,
        "converted_student_code": student.student_code if student is not None else None,
        "converted_classroom_name": classroom_name,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _active_academic_year():
    config = SchoolConfig.objects.select_related("academic_year").first()
    if config is not None and config.academic_year is not None:
        return config, config.academic_year
    year = AcademicYear.objects.filter(is_current=True).first()
    return config, year


def _classroom_options(campus, grade_level, academic_year):
    if academic_year is None:
        return []
    rows = (
        Classroom.objects.filter(
            campus=campus,
            grade_level=grade_level,
            academic_year=academic_year,
        )
        .select_related("grade_level", "department")
        .annotate(
            enrolled_count=Count(
                "students",
                filter=Q(students__status__in=ROSTER_STATUSES),
            )
        )
        .order_by("section_name")
    )
    out = []
    for row in rows:
        enrolled = row.enrolled_count or 0
        out.append(
            {
                "id": str(row.pk),
                "display_name": row.display_name,
                "section_name": row.section_name,
                "session": row.session,
                "session_label": row.get_session_display(),
                "department_name": row.department.name if row.department_id else None,
                "enrolled_count": enrolled,
                "capacity": row.capacity,
                "is_full": enrolled >= row.capacity,
            }
        )
    return out


def _matched_guardian_payload(phone):
    if not phone:
        return None
    guardian = (
        GuardianProfile.objects.filter(phone=phone)
        .annotate(children_count=Count("child_links"))
        .order_by("created_at")
        .first()
    )
    if guardian is None:
        return None
    return {
        "id": str(guardian.pk),
        "full_name": guardian.full_name,
        "phone": guardian.phone,
        "email": guardian.email,
        "children_count": guardian.children_count or 0,
    }


def list_applicants(params, memberships):
    _assert_read(memberships)
    roles = _roles(memberships)
    can_write = bool(roles.intersection(WRITE_ROLES))

    base_qs = _applicants_for_actor(memberships)
    stage_counts = {stage: 0 for stage in ALL_STAGES}
    for item in base_qs.values("stage").annotate(total=Count("id")):
        stage_counts[item["stage"]] = item["total"]

    filtered = base_qs
    q = str(params.get("q") or params.get("search") or "").strip()
    if q:
        filtered = filtered.filter(
            Q(full_name__icontains=q)
            | Q(guardian_name__icontains=q)
            | Q(guardian_phone__icontains=q)
            | Q(previous_school__icontains=q)
            | Q(target_grade__name__icontains=q)
            | Q(target_campus__name__icontains=q)
        )
    campus_id = str(params.get("campus_id") or "").strip()
    if campus_id:
        filtered = filtered.filter(target_campus_id=campus_id)
    grade_level_id = str(params.get("grade_level_id") or "").strip()
    if grade_level_id:
        filtered = filtered.filter(target_grade_id=grade_level_id)
    stage = str(params.get("stage") or "").strip()
    archive_mode = str(params.get("archive") or "active").strip().lower()
    if stage:
        if stage not in ALL_STAGES:
            _invalid("stage", "Unknown admissions stage.")
        filtered = filtered.filter(stage=stage)
    elif archive_mode == "active":
        filtered = filtered.filter(stage__in=ACTIVE_STAGES)
    elif archive_mode == "archived":
        filtered = filtered.filter(stage__in=ARCHIVED_STAGES)

    applicants = [_serialize_applicant(row) for row in filtered]
    total_all = sum(stage_counts.values())
    archived_count = sum(stage_counts[s] for s in ARCHIVED_STAGES)
    open_count = total_all - stage_counts[AdmissionApplicant.Stage.ENROLLED] - archived_count

    return {
        "stages": [
            {"id": s, "label": STAGE_LABEL[s], "is_archived": s in ARCHIVED_STAGES}
            for s in (*ACTIVE_STAGES, *ARCHIVED_STAGES)
        ],
        "summary": {
            "total": total_all,
            "open": open_count,
            "archived": archived_count,
            "by_stage": stage_counts,
        },
        "permissions": {
            "can_write": can_write,
            "can_delete": can_write,
            "can_enroll": can_write,
        },
        "applicants": applicants,
    }


def get_applicant(applicant_id, memberships):
    _assert_read(memberships)
    row = _applicants_for_actor(memberships).filter(pk=applicant_id).first()
    if row is None:
        raise NotFound("Applicant not found.")

    payload = _serialize_applicant(row)
    _, academic_year = _active_academic_year()
    fees = default_enrollment_fees(
        row.target_grade,
        academic_year=academic_year,
        campus=row.target_campus,
    )
    payload["classrooms"] = _classroom_options(row.target_campus, row.target_grade, academic_year)
    payload["matched_guardian"] = _matched_guardian_payload(row.guardian_phone)
    payload["default_fees"] = {
        "tuition_lrd": fees["tuition_lrd"],
        "registration_id_lrd": fees["registration_id_lrd"],
        "total_lrd": fees["total_lrd"],
    }
    if row.converted_student is not None:
        invoice = (
            StudentInvoice.objects.filter(student=row.converted_student)
            .order_by("-created_at")
            .first()
        )
        payload["enrollment_summary"] = {
            "student_id": str(row.converted_student.pk),
            "student_code": row.converted_student.student_code,
            "full_name": row.converted_student.full_name,
            "classroom_name": (
                row.converted_student.current_classroom.display_name
                if row.converted_student.current_classroom
                else None
            ),
            "invoice": (
                None
                if invoice is None
                else {
                    "id": str(invoice.pk),
                    "invoice_number": invoice.invoice_number,
                    "total_lrd": float(invoice.total_lrd),
                    "balance_lrd": float(invoice.balance_lrd),
                    "status": invoice.status,
                }
            ),
        }
    else:
        payload["enrollment_summary"] = None
    return payload


def create_applicant(payload, memberships, actor):
    _assert_write(memberships)
    campus_id = str(payload.get("target_campus_id") or "").strip()
    campus = Campus.objects.filter(pk=campus_id).first() if campus_id else None
    if campus is None:
        _invalid("target_campus_id", "Select a valid campus.")
    _assert_campus_access(memberships, campus.pk)

    grade_id = str(payload.get("target_grade_id") or "").strip()
    grade = (
        GradeLevel.objects.select_related("division").filter(pk=grade_id).first()
        if grade_id
        else None
    )
    if grade is None:
        _invalid("target_grade_id", "Select a valid grade level.")

    stage = str(payload.get("stage") or AdmissionApplicant.Stage.INQUIRY).strip()
    if stage not in ALL_STAGES:
        _invalid("stage", "Unknown admissions stage.")
    if stage == AdmissionApplicant.Stage.ENROLLED:
        _invalid("stage", "Create the applicant before enrolling them.")

    applicant = AdmissionApplicant.objects.create(
        full_name=_required_text(payload.get("full_name"), "full_name", max_length=160),
        date_of_birth=_parse_dob(payload.get("date_of_birth")),
        gender=_parse_gender(payload.get("gender")),
        target_campus=campus,
        target_grade=grade,
        previous_school=_optional_text(
            payload.get("previous_school"), "previous_school", max_length=200
        ),
        guardian_name=_required_text(
            payload.get("guardian_name"), "guardian_name", max_length=160
        ),
        guardian_phone=_parse_phone(payload.get("guardian_phone")),
        stage=stage,
        placement_test_score=_parse_score(payload.get("placement_test_score")),
        notes=_optional_text(payload.get("notes"), "notes", max_length=2000),
    )
    actor_name = _actor_name(actor)
    write_audit_event(
        actor=actor,
        actor_name=actor_name,
        role=_actor_role(memberships),
        campus_id=campus.pk,
        app_scope="demo",
        module="admissions",
        entity_type="AdmissionApplicant",
        entity_id=str(applicant.pk),
        action="created",
        after_json={"full_name": applicant.full_name, "stage": applicant.stage},
        headline=f"{actor_name} added applicant {applicant.full_name}",
    )
    return get_applicant(applicant.pk, memberships)


def update_applicant(applicant_id, payload, memberships, actor):
    _assert_write(memberships)
    row = _applicants_for_actor(memberships, allowed_roles=WRITE_ROLES).filter(pk=applicant_id).first()
    if row is None:
        raise NotFound("Applicant not found.")

    if "full_name" in payload:
        row.full_name = _required_text(payload.get("full_name"), "full_name", max_length=160)
    if "date_of_birth" in payload:
        row.date_of_birth = _parse_dob(payload.get("date_of_birth"))
    if "gender" in payload:
        row.gender = _parse_gender(payload.get("gender"))
    if "target_campus_id" in payload:
        campus_id = str(payload.get("target_campus_id") or "").strip()
        campus = Campus.objects.filter(pk=campus_id).first() if campus_id else None
        if campus is None:
            _invalid("target_campus_id", "Select a valid campus.")
        _assert_campus_access(memberships, campus.pk)
        row.target_campus = campus
    if "target_grade_id" in payload:
        grade_id = str(payload.get("target_grade_id") or "").strip()
        grade = GradeLevel.objects.filter(pk=grade_id).first() if grade_id else None
        if grade is None:
            _invalid("target_grade_id", "Select a valid grade level.")
        row.target_grade = grade
    if "previous_school" in payload:
        row.previous_school = _optional_text(
            payload.get("previous_school"), "previous_school", max_length=200
        )
    if "guardian_name" in payload:
        row.guardian_name = _required_text(
            payload.get("guardian_name"), "guardian_name", max_length=160
        )
    if "guardian_phone" in payload:
        row.guardian_phone = _parse_phone(payload.get("guardian_phone"))
    if "placement_test_score" in payload:
        row.placement_test_score = _parse_score(payload.get("placement_test_score"))
    if "notes" in payload:
        row.notes = _optional_text(payload.get("notes"), "notes", max_length=2000)
    if "stage" in payload and payload.get("stage") != row.stage:
        next_stage = str(payload.get("stage") or "").strip()
        if row.stage == AdmissionApplicant.Stage.ENROLLED:
            _invalid("stage", "Enrolled applicant stage cannot be changed.")
        if next_stage not in ALL_STAGES or next_stage == AdmissionApplicant.Stage.ENROLLED:
            _invalid("stage", "Use the enroll endpoint to enroll an applicant.")
        row.stage = next_stage

    row.save()
    actor_name = _actor_name(actor)
    write_audit_event(
        actor=actor,
        actor_name=actor_name,
        role=_actor_role(memberships),
        campus_id=row.target_campus_id,
        app_scope="demo",
        module="admissions",
        entity_type="AdmissionApplicant",
        entity_id=str(row.pk),
        action="updated",
        after_json={"stage": row.stage, "placement_test_score": str(row.placement_test_score)},
        headline=f"{actor_name} updated applicant {row.full_name}",
    )
    return get_applicant(row.pk, memberships)


def delete_applicant(applicant_id, memberships, actor):
    _assert_write(memberships)
    row = _applicants_for_actor(memberships, allowed_roles=WRITE_ROLES).filter(pk=applicant_id).first()
    if row is None:
        raise NotFound("Applicant not found.")
    if row.stage == AdmissionApplicant.Stage.ENROLLED or row.converted_student_id is not None:
        raise EnvelopeError(
            400,
            "already_enrolled",
            "Enrolled applicants cannot be removed from admissions.",
        )
    name = row.full_name
    campus_id = row.target_campus_id
    pk_str = str(row.pk)
    row.delete()
    actor_name = _actor_name(actor)
    write_audit_event(
        actor=actor,
        actor_name=actor_name,
        role=_actor_role(memberships),
        campus_id=campus_id,
        app_scope="demo",
        module="admissions",
        entity_type="AdmissionApplicant",
        entity_id=pk_str,
        action="deleted",
        headline=f"{actor_name} removed applicant {name}",
    )


def transition_stage(applicant_id, payload, memberships, actor):
    _assert_write(memberships)
    next_stage = str(payload.get("stage") or "").strip()
    if next_stage not in ALL_STAGES:
        _invalid("stage", "Select a valid admissions stage.")
    if next_stage == AdmissionApplicant.Stage.ENROLLED:
        return convert_applicant_to_student(applicant_id, payload, memberships, actor)

    with transaction.atomic():
        row = (
            _applicants_for_actor(memberships, allowed_roles=WRITE_ROLES)
            .select_for_update(of=("self",))
            .filter(pk=applicant_id)
            .first()
        )
        if row is None:
            raise NotFound("Applicant not found.")
        if row.stage == AdmissionApplicant.Stage.ENROLLED or row.converted_student_id is not None:
            raise EnvelopeError(
                400,
                "already_enrolled",
                "Enrolled applicants cannot be moved back to an earlier stage.",
            )
        prev_stage = row.stage
        row.stage = next_stage
        update_fields = ["stage", "updated_at"]
        if "placement_test_score" in payload:
            row.placement_test_score = _parse_score(payload.get("placement_test_score"))
            update_fields.append("placement_test_score")
        if "notes" in payload:
            row.notes = _optional_text(payload.get("notes"), "notes", max_length=2000)
            update_fields.append("notes")
        row.save(update_fields=update_fields)
        actor_name = _actor_name(actor)
        write_audit_event(
            actor=actor,
            actor_name=actor_name,
            role=_actor_role(memberships),
            campus_id=row.target_campus_id,
            app_scope="demo",
            module="admissions",
            entity_type="AdmissionApplicant",
            entity_id=str(row.pk),
            action="stage_changed",
            before_json={"stage": prev_stage},
            after_json={"stage": next_stage},
            headline=(
                f"{actor_name} moved {row.full_name} to {STAGE_LABEL.get(next_stage, next_stage)}"
            ),
        )
    return get_applicant(applicant_id, memberships)


def _allocate_invoice_number(academic_year):
    year_token = academic_year.label.replace("/", "")[:8]
    prefix = f"INV-{year_token}-"
    latest = (
        StudentInvoice.objects.select_for_update()
        .filter(invoice_number__startswith=prefix)
        .order_by("-invoice_number")
        .values_list("invoice_number", flat=True)
        .first()
    )
    seq = 1
    if latest:
        try:
            seq = int(latest.rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = StudentInvoice.objects.count() + 1
    return f"{prefix}{seq:05d}"


def _resolve_classroom(applicant, academic_year, classroom_id):
    base = (
        Classroom.objects.filter(
            campus=applicant.target_campus,
            grade_level=applicant.target_grade,
            academic_year=academic_year,
        )
        .annotate(
            enrolled_count=Count(
                "students",
                filter=Q(students__status__in=ROSTER_STATUSES),
            )
        )
        .order_by("section_name")
    )
    if classroom_id:
        selected = base.filter(pk=classroom_id).first()
        if selected is None:
            _invalid(
                "classroom_id",
                "Select a classroom matching the applicant's campus, grade, and active academic year.",
            )
        return selected
    candidates = list(base)
    if not candidates:
        raise EnvelopeError(
            400,
            "no_classroom",
            "No classroom exists for this campus and grade in the active academic year.",
        )
    for item in candidates:
        if (item.enrolled_count or 0) < item.capacity:
            return item
    return candidates[0]


def _resolve_guardian(applicant, payload):
    guardian_id = str(payload.get("guardian_id") or "").strip()
    create_new = _parse_bool(payload.get("create_new_guardian"), default=False)
    try:
        phone = normalize_liberian_phone(applicant.guardian_phone)
    except InvalidLiberianPhone:
        phone = applicant.guardian_phone

    if guardian_id:
        guardian = GuardianProfile.objects.filter(pk=guardian_id).first()
        if guardian is None:
            _invalid("guardian_id", "Selected guardian was not found.")
        return guardian

    if not create_new and phone:
        existing = GuardianProfile.objects.filter(phone=phone).order_by("created_at").first()
        if existing is not None:
            return existing

    return GuardianProfile.objects.create(
        full_name=applicant.guardian_name,
        phone=phone,
        status=GuardianProfile.Status.ACTIVE,
    )


def convert_applicant_to_student(applicant_id, payload, memberships, actor):
    _assert_write(memberships)
    payload = payload or {}
    accept_and_enroll = _parse_bool(payload.get("accept_and_enroll"), default=False)
    classroom_id = str(payload.get("classroom_id") or "").strip()
    relationship = str(
        payload.get("relationship") or StudentGuardianLink.Relationship.GUARDIAN
    ).strip()
    if relationship not in set(StudentGuardianLink.Relationship.values):
        _invalid("relationship", "Select a valid guardian relationship.")

    with transaction.atomic():
        applicant = (
            _applicants_for_actor(memberships, allowed_roles=WRITE_ROLES)
            .select_for_update(of=("self",))
            .filter(pk=applicant_id)
            .first()
        )
        if applicant is None:
            raise NotFound("Applicant not found.")
        if (
            applicant.stage == AdmissionApplicant.Stage.ENROLLED
            or applicant.converted_student_id is not None
        ):
            raise EnvelopeError(
                400,
                "already_enrolled",
                "This applicant has already been enrolled.",
            )
        if applicant.stage in ARCHIVED_STAGES:
            raise EnvelopeError(
                400,
                "archived_applicant",
                "Waitlisted or declined applicants must be restored to Accepted before enrolling.",
            )
        if applicant.stage != AdmissionApplicant.Stage.ACCEPTED and not accept_and_enroll:
            raise EnvelopeError(
                400,
                "acceptance_required",
                "Applicant must be Accepted before enrolling, or confirm Accept & Enroll.",
            )

        config, academic_year = _active_academic_year()
        if academic_year is None:
            raise EnvelopeError(
                400,
                "missing_academic_year",
                "Configure an active academic year before enrolling applicants.",
            )

        classroom = _resolve_classroom(applicant, academic_year, classroom_id)
        guardian = _resolve_guardian(applicant, payload)

        fees = default_enrollment_fees(
            applicant.target_grade,
            academic_year=academic_year,
            campus=applicant.target_campus,
            session=classroom.session,
        )
        has_custom_tuition = "tuition_lrd" in payload and payload.get("tuition_lrd") not in (None, "")
        has_custom_reg = "registration_id_lrd" in payload and payload.get("registration_id_lrd") not in (None, "")
        if fees["_schedule"] is not None and not has_custom_tuition and not has_custom_reg:
            itemized = dict(fees["_itemized"])
            total_lrd = fees["_total"]
        else:
            tuition_lrd = _parse_money(payload.get("tuition_lrd"), "tuition_lrd", fees["_tuition"])
            registration_lrd = _parse_money(
                payload.get("registration_id_lrd"),
                "registration_id_lrd",
                fees["_registration"],
            )
            total_lrd = (tuition_lrd + registration_lrd).quantize(Decimal("0.01"))
            itemized = {
                "tuition_lrd": str(tuition_lrd),
                "registration_id_lrd": str(registration_lrd),
            }
        fx = config.lrd_per_usd if config is not None else Decimal("192.00")

        student_code = allocate_student_code()
        student = Student.objects.create(
            student_code=student_code,
            full_name=applicant.full_name,
            campus=applicant.target_campus,
            current_classroom=classroom,
            status=Student.Status.ACTIVE,
            is_waec_candidate=applicant.target_grade.name in {"Grade 9", "Grade 12"},
            date_of_birth=applicant.date_of_birth,
            gender=applicant.gender,
        )
        StudentGuardianLink.objects.create(
            student=student,
            guardian=guardian,
            relationship=relationship,
            is_primary=True,
            is_financial_responsible=True,
        )
        invoice = StudentInvoice.objects.create(
            invoice_number=_allocate_invoice_number(academic_year),
            student=student,
            academic_year=academic_year,
            fee_schedule=fees["_schedule"],
            session=classroom.session,
            itemized=itemized,
            total_lrd=total_lrd,
            discount_lrd=Decimal("0"),
            paid_lrd=Decimal("0"),
            balance_lrd=total_lrd,
            status=StudentInvoice.Status.OPEN,
            fx_rate_snapshot=fx,
        )

        prev_stage = applicant.stage
        applicant.stage = AdmissionApplicant.Stage.ENROLLED
        applicant.converted_student = student
        applicant.save(update_fields=["stage", "converted_student", "updated_at"])

        actor_name = _actor_name(actor)
        write_audit_event(
            actor=actor,
            actor_name=actor_name,
            role=_actor_role(memberships),
            campus_id=applicant.target_campus_id,
            app_scope="demo",
            module="admissions",
            entity_type="AdmissionApplicant",
            entity_id=str(applicant.pk),
            action="enrolled",
            before_json={"stage": prev_stage},
            after_json={
                "stage": AdmissionApplicant.Stage.ENROLLED,
                "student_id": str(student.pk),
                "student_code": student.student_code,
                "guardian_id": str(guardian.pk),
                "classroom_id": str(classroom.pk),
                "invoice_id": str(invoice.pk),
                "invoice_number": invoice.invoice_number,
                "total_lrd": str(total_lrd),
            },
            headline=f"{actor_name} enrolled {applicant.full_name} as {student.student_code}",
        )

    return get_applicant(applicant_id, memberships)
