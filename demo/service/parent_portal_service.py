"""Parent/Guardian self-service portal domain queries and preferences."""

from uuid import UUID

from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.permissions import PARENT
from core.service.audit_service import write_audit_event
from demo.models import (
    ClassSubjectAssignment,
    ExamClearance,
    GradeEntry,
    GuardianProfile,
    Student,
    StudentGuardianLink,
    SubjectSummary,
)
from demo.service.finance_read import balance_lrd, clearance_label
from demo.service.portal_read import (
    PERIOD_ORDER,
    active_academic_year,
    get_school_config,
    marking_periods_payload,
    recent_conduct_payload,
    report_card_gate,
    school_meta_payload,
    student_attendance_counts,
    student_attendance_summary_and_records,
    student_bus_summary,
    student_fees_payload,
    student_library_counts,
    student_library_payload,
    student_timetable_payload,
    student_transport_payload,
    term_summary_payload,
    waec_payload,
)


def _roles(memberships):
    return {row.role for row in memberships}


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        raise ValidationError({field: [f"Enter a valid {field.replace('_', ' ')}."]}) from None


def _guardian_for_parent(memberships, actor):
    if PARENT not in _roles(memberships):
        raise PermissionDenied("Parent portal endpoints are restricted to guardians.")
    if actor is None:
        raise PermissionDenied()
    guardian = GuardianProfile.objects.filter(
        user=actor,
        status=GuardianProfile.Status.ACTIVE,
    ).first()
    if guardian is None:
        raise PermissionDenied("Active guardian profile was not found for this account.")
    return guardian


def _linked_student_or_error(guardian, student_id, actor):
    uid = _parse_uuid(student_id, "student_id")
    student = (
        Student.objects.select_related(
            "campus",
            "current_classroom",
            "current_classroom__academic_year",
            "current_classroom__grade_level",
            "current_classroom__grade_level__division",
            "current_classroom__department",
            "current_classroom__homeroom_teacher",
        )
        .filter(pk=uid)
        .first()
    )
    if student is None:
        raise NotFound("Student was not found.")
    link = (
        StudentGuardianLink.objects.filter(guardian=guardian, student=student)
        .select_related("guardian")
        .first()
    )
    if link is None:
        write_audit_event(
            actor=actor,
            role=PARENT,
            campus_id=student.campus_id,
            app_scope="demo",
            module="portal",
            entity_type="student",
            entity_id=str(student.pk),
            action="portal_access_denied",
            headline=f"Denied cross-parent access to student {student.student_code}",
        )
        raise PermissionDenied("You do not have access to this student.")
    return student, link


def _child_summary_payload(student, link, config):
    classroom = student.current_classroom
    active_period_id = config.active_marking_period_id
    clearance = clearance_label(student, marking_period_id=active_period_id)
    if clearance is None:
        clearance = clearance_label(student)
    return {
        "id": str(student.pk),
        "student_code": student.student_code,
        "full_name": student.full_name,
        "status": student.status,
        "relationship": link.relationship,
        "relationship_label": link.get_relationship_display(),
        "is_primary": bool(link.is_primary),
        "is_financial_responsible": bool(link.is_financial_responsible),
        "campus_id": str(student.campus_id),
        "campus_name": student.campus.name if student.campus_id else "",
        "classroom_id": str(classroom.pk) if classroom else None,
        "classroom_name": classroom.display_name if classroom else None,
        "grade_name": classroom.grade_level.name if classroom and classroom.grade_level_id else None,
        "division_name": (
            classroom.grade_level.division.name
            if classroom and classroom.grade_level_id and classroom.grade_level.division_id
            else None
        ),
        "department_name": (
            classroom.department.name if classroom and classroom.department_id else None
        ),
        "session": classroom.session if classroom else None,
        "homeroom_teacher_name": (
            classroom.homeroom_teacher.display_name
            if classroom and classroom.homeroom_teacher_id
            else None
        ),
        "attendance_pct": (
            float(student.attendance_pct) if student.attendance_pct is not None else None
        ),
        "yearly_attendance_pct": (
            float(student.yearly_attendance_pct)
            if student.yearly_attendance_pct is not None
            else None
        ),
        "is_waec_candidate": bool(student.is_waec_candidate),
        "balance_lrd": balance_lrd(student),
        "clearance_status": clearance,
        "report_card_blocked": bool(
            config.hold_blocks_portal_report_card and clearance == ExamClearance.Status.HOLD
        ),
    }


def _preferences_payload(guardian):
    return {
        "guardian_id": str(guardian.pk),
        "full_name": guardian.full_name,
        "phone": guardian.phone,
        "whatsapp_phone": guardian.whatsapp_phone,
        "email": guardian.email,
        "sms_consent": bool(guardian.sms_consent),
        "email_consent": bool(guardian.email_consent),
    }


def list_portal_children(memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    config = get_school_config()
    year = active_academic_year(config)
    links = (
        StudentGuardianLink.objects.filter(guardian=guardian)
        .select_related(
            "student",
            "student__campus",
            "student__current_classroom",
            "student__current_classroom__grade_level",
            "student__current_classroom__grade_level__division",
            "student__current_classroom__department",
            "student__current_classroom__homeroom_teacher",
        )
        .order_by("-is_primary", "student__student_code")
    )
    children = [_child_summary_payload(link.student, link, config) for link in links]
    return {
        "guardian": _preferences_payload(guardian),
        "school": school_meta_payload(config, year),
        "children": children,
    }


def get_child_overview(student_id, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    year = active_academic_year(config)
    summary = _child_summary_payload(student, link, config)

    return {
        "student": summary,
        "term_summary": term_summary_payload(student, student.current_classroom),
        "attendance": student_attendance_counts(student),
        "waec": waec_payload(student, year),
        "report_card": report_card_gate(student, config),
        "bus_assignment": student_bus_summary(student, year),
        "library": student_library_counts(student),
        "recent_conduct": recent_conduct_payload(student),
        "lrd_per_usd": float(config.lrd_per_usd),
    }


def get_child_attendance(student_id, params, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    summary, rows = student_attendance_summary_and_records(student, params)

    return {
        "student": _child_summary_payload(student, link, config),
        "summary": summary,
        "records": rows,
    }


def get_child_grades(student_id, params, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    year = active_academic_year(config)
    classroom = student.current_classroom

    periods = marking_periods_payload(year)
    subjects_payload = []
    term_summary = None
    if classroom is not None:
        assignments = list(
            ClassSubjectAssignment.objects.filter(classroom=classroom)
            .select_related("subject", "teacher")
            .order_by("subject__sort_order", "subject__name")
        )
        entries = list(
            GradeEntry.objects.filter(student=student, classroom=classroom).select_related(
                "subject", "marking_period"
            )
        )
        entry_by_subj_code = {
            (entry.subject_id, entry.marking_period.code): entry for entry in entries
        }
        summaries = {
            row.subject_id: row
            for row in SubjectSummary.objects.filter(student=student, classroom=classroom)
        }

        seen_subject_ids = set()
        ordered_subjects = []
        for assignment in assignments:
            seen_subject_ids.add(assignment.subject_id)
            ordered_subjects.append((assignment.subject, assignment.teacher))
        for entry in entries:
            if entry.subject_id not in seen_subject_ids:
                seen_subject_ids.add(entry.subject_id)
                ordered_subjects.append((entry.subject, None))

        for subject, teacher in ordered_subjects:
            scores = {}
            remarks = []
            for code in PERIOD_ORDER:
                entry = entry_by_subj_code.get((subject.pk, code))
                scores[code] = float(entry.score) if entry is not None else None
                if entry is not None and entry.teacher_remark:
                    remarks.append({"period": code, "remark": entry.teacher_remark})
            ss = summaries.get(subject.pk)
            subjects_payload.append(
                {
                    "subject_id": str(subject.pk),
                    "subject_code": subject.code,
                    "subject_name": subject.name,
                    "teacher_name": teacher.display_name if teacher else None,
                    "scores": scores,
                    "sem1_avg": float(ss.sem1_avg) if ss and ss.sem1_avg is not None else None,
                    "sem2_avg": float(ss.sem2_avg) if ss and ss.sem2_avg is not None else None,
                    "yearly_avg": float(ss.yearly_avg) if ss and ss.yearly_avg is not None else None,
                    "rank": ss.rank if ss else None,
                    "standing": ss.standing if ss else None,
                    "standing_label": ss.get_standing_display() if ss and ss.standing else None,
                    "remarks": remarks,
                }
            )

        term_summary = term_summary_payload(student, classroom)

    return {
        "student": _child_summary_payload(student, link, config),
        "academic_year": year.label if year else None,
        "pass_threshold": float(config.pass_threshold),
        "honor_roll_threshold": float(config.honor_roll_threshold),
        "periods": periods,
        "term_summary": term_summary,
        "subjects": subjects_payload,
        "waec": waec_payload(student, year),
        "report_card": report_card_gate(student, config),
    }


def get_child_fees(student_id, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    fees = student_fees_payload(student, config)
    return {
        "student": _child_summary_payload(student, link, config),
        **fees,
    }


def get_child_timetable(student_id, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    timetable = student_timetable_payload(student)
    return {
        "student": _child_summary_payload(student, link, config),
        **timetable,
    }


def get_child_transport(student_id, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    year = active_academic_year(config)
    return {
        "student": _child_summary_payload(student, link, config),
        "assignment": student_transport_payload(student, year),
    }


def get_child_library(student_id, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    student, link = _linked_student_or_error(guardian, student_id, actor)
    config = get_school_config()
    library = student_library_payload(student)
    return {
        "student": _child_summary_payload(student, link, config),
        **library,
    }


def get_parent_preferences(memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    return _preferences_payload(guardian)


def update_parent_preferences(data, memberships, actor):
    guardian = _guardian_for_parent(memberships, actor)
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Invalid payload."]})

    before = {
        "sms_consent": bool(guardian.sms_consent),
        "email_consent": bool(guardian.email_consent),
        "whatsapp_phone": guardian.whatsapp_phone,
    }
    updated = []
    if "sms_consent" in data:
        if not isinstance(data["sms_consent"], bool):
            raise ValidationError({"sms_consent": ["SMS consent must be true or false."]})
        guardian.sms_consent = data["sms_consent"]
        updated.append("sms_consent")
    if "email_consent" in data:
        if not isinstance(data["email_consent"], bool):
            raise ValidationError({"email_consent": ["Email consent must be true or false."]})
        guardian.email_consent = data["email_consent"]
        updated.append("email_consent")
    if "whatsapp_phone" in data:
        guardian.whatsapp_phone = str(data.get("whatsapp_phone") or "").strip()[:20]
        updated.append("whatsapp_phone")

    if updated:
        guardian.save(update_fields=[*updated, "updated_at"])
        after = {
            "sms_consent": bool(guardian.sms_consent),
            "email_consent": bool(guardian.email_consent),
            "whatsapp_phone": guardian.whatsapp_phone,
        }
        write_audit_event(
            actor=actor,
            role=PARENT,
            app_scope="demo",
            module="portal",
            entity_type="guardian_profile",
            entity_id=str(guardian.pk),
            action="guardian_preferences_updated",
            before_json=before,
            after_json=after,
            headline=f"Updated portal communication preferences for {guardian.full_name}",
        )

    return _preferences_payload(guardian)
