"""Server-side PDF report cards, Senior High transcripts, class grade sheets, and bulk ZIP exports."""

import csv
import io
import zipfile
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.text import slugify
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from weasyprint import HTML

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.integrations.broker import guard_broker_url
from core.integrations.storage import (
    assert_storage_configured,
    download_url_for_key,
)
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    AttendanceRecord,
    ClassSubjectAssignment,
    Classroom,
    ConductNote,
    ExamClearance,
    GradeEntry,
    MarkingPeriod,
    ReportExportJob,
    SchoolConfig,
    StaffProfile,
    Student,
    StudentGuardianLink,
    Subject,
    SubjectSummary,
    TermSummary,
    WaecCandidate,
)
from demo.service import grading_service as grading

STAFF_REPORT_ROLES = frozenset(
    {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS}
)
ALL_REPORT_ROLES = STAFF_REPORT_ROLES | frozenset({TEACHER, PARENT, STUDENT})
SENIOR_HIGH_GRADES = ("Grade 10", "Grade 11", "Grade 12")
PRESENT_LIKE_STATUSES = (
    AttendanceRecord.Status.PRESENT,
    AttendanceRecord.Status.LATE,
)

SCOPE_LABELS = {
    ReportExportJob.Scope.ANNUAL: "Annual Report Card",
    ReportExportJob.Scope.SEMESTER_1: "Semester 1 Report Card",
    ReportExportJob.Scope.SEMESTER_2: "Semester 2 Report Card",
    ReportExportJob.Scope.PERIOD: "Marking Period Report Card",
}


def _roles(memberships):
    return {row.role for row in memberships}


def _is_internal_staff(roles):
    return bool(roles.intersection(STAFF_REPORT_ROLES | {TEACHER}))


def _is_office(roles):
    return bool(roles.intersection(STAFF_REPORT_ROLES))


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _config():
    config = SchoolConfig.objects.select_related(
        "academic_year",
        "active_marking_period",
    ).first()
    if config is None:
        raise EnvelopeError(
            503,
            "school_config_missing",
            "School settings are not configured.",
        )
    return config


def _fmt_score(value):
    if value is None:
        return "—"
    return f"{Decimal(value):.2f}"


def _principal_name():
    profile = (
        StaffProfile.objects.filter(
            role=StaffProfile.Role.PRINCIPAL,
            employment_status=StaffProfile.EmploymentStatus.ACTIVE,
        )
        .order_by("staff_code")
        .first()
    )
    return profile.full_name if profile else "School Principal"


def _registrar_name():
    profile = (
        StaffProfile.objects.filter(
            role=StaffProfile.Role.REGISTRAR,
            employment_status=StaffProfile.EmploymentStatus.ACTIVE,
        )
        .order_by("staff_code")
        .first()
    )
    return profile.full_name if profile else "School Registrar"


def _audit_report(*, actor, memberships, action, entity_type, entity_id, headline, campus_id=None):
    roles = _roles(memberships)
    role = ""
    for candidate in (
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        PARENT,
        STUDENT,
    ):
        if candidate in roles:
            role = candidate
            break
    write_audit_event(
        actor=actor,
        role=role,
        campus_id=campus_id,
        app_scope="demo",
        module="reports",
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        headline=headline,
    )


def _assert_student_access(student, memberships, actor=None):
    roles = _roles(memberships)
    if not roles.intersection(ALL_REPORT_ROLES):
        raise PermissionDenied()
    if _is_office(roles):
        return
    if TEACHER in roles:
        user_ids = {row.user_id for row in memberships if row.role == TEACHER}
        classroom = student.current_classroom
        if classroom is not None:
            if classroom.homeroom_teacher_id in user_ids:
                return
            if ClassSubjectAssignment.objects.filter(
                classroom=classroom, teacher_id__in=user_ids
            ).exists():
                return
    if PARENT in roles:
        user_ids = {row.user_id for row in memberships if row.role == PARENT}
        if StudentGuardianLink.objects.filter(
            student=student, guardian__user_id__in=user_ids
        ).exists():
            return
        if actor is not None:
            write_audit_event(
                actor=actor,
                role=PARENT,
                campus_id=student.campus_id,
                app_scope="demo",
                module="portal",
                entity_type="student",
                entity_id=str(student.pk),
                action="portal_access_denied",
                headline=f"Denied cross-parent access to report card for {student.student_code}",
            )
        raise PermissionDenied("You do not have access to this student's report card.")
    if STUDENT in roles:
        user_ids = {row.user_id for row in memberships if row.role == STUDENT}
        if student.user_id in user_ids:
            return
        if actor is not None:
            write_audit_event(
                actor=actor,
                role=STUDENT,
                campus_id=student.campus_id,
                app_scope="demo",
                module="portal",
                entity_type="student",
                entity_id=str(student.pk),
                action="portal_access_denied",
                headline=f"Denied cross-student access to report card for {student.student_code}",
            )
        raise PermissionDenied("You can only access your own report card.")
    raise PermissionDenied()


def _assert_published_scope(academic_year_id, scope, marking_period):
    if scope == ReportExportJob.Scope.PERIOD:
        if marking_period is None or not marking_period.is_locked:
            raise EnvelopeError(
                403,
                "period_unpublished",
                "This marking period has not been published yet.",
            )
        return
    locked_qs = MarkingPeriod.objects.filter(
        academic_year_id=academic_year_id,
        is_locked=True,
    )
    if scope == ReportExportJob.Scope.SEMESTER_1:
        if not locked_qs.filter(semester=1).exists():
            raise EnvelopeError(
                403,
                "period_unpublished",
                "No Semester 1 marking periods have been published yet.",
            )
        return
    if scope == ReportExportJob.Scope.SEMESTER_2:
        if not locked_qs.filter(semester=2).exists():
            raise EnvelopeError(
                403,
                "period_unpublished",
                "No Semester 2 marking periods have been published yet.",
            )
        return
    if not locked_qs.exists():
        raise EnvelopeError(
            403,
            "period_unpublished",
            "No marking periods have been published for this academic year yet.",
        )


def _assert_clearance_for_portal(student, config, memberships, marking_period=None):
    roles = _roles(memberships)
    if _is_internal_staff(roles):
        return
    if not config.hold_blocks_portal_report_card:
        return

    clearance = None
    if marking_period is not None:
        clearance = ExamClearance.objects.filter(
            student=student, marking_period=marking_period
        ).first()
    if clearance is None and config.active_marking_period_id:
        clearance = ExamClearance.objects.filter(
            student=student, marking_period_id=config.active_marking_period_id
        ).first()
    if clearance is None:
        clearance = (
            ExamClearance.objects.filter(student=student)
            .order_by("-updated_at")
            .first()
        )
    if clearance is not None:
        from demo.service.finance_read import effective_clearance_status

        if effective_clearance_status(clearance) == ExamClearance.Status.HOLD:
            raise EnvelopeError(
                403,
                "clearance_hold",
                (
                    "Report card downloads are temporarily withheld because exam clearance "
                    "is on Hold. Please contact the Business Manager."
                ),
            )


def _resolve_scope(query_params, academic_year_id):
    raw_scope = str(query_params.get("scope") or ReportExportJob.Scope.ANNUAL).strip().lower()
    allowed = {choice.value for choice in ReportExportJob.Scope}
    if raw_scope not in allowed:
        _invalid("scope", "Scope must be annual, semester_1, semester_2, or period.")

    marking_period = None
    if raw_scope == ReportExportJob.Scope.PERIOD:
        raw_period = query_params.get("marking_period_id")
        if raw_period:
            period_id = _parse_uuid(raw_period, "marking_period_id")
            marking_period = MarkingPeriod.objects.filter(
                pk=period_id, academic_year_id=academic_year_id
            ).first()
            if marking_period is None:
                _invalid("marking_period_id", "Marking period was not found for this year.")
        else:
            config = _config()
            if (
                config.active_marking_period_id
                and config.active_marking_period.academic_year_id == academic_year_id
            ):
                marking_period = config.active_marking_period
            else:
                marking_period = (
                    MarkingPeriod.objects.filter(academic_year_id=academic_year_id)
                    .order_by("code")
                    .first()
                )
    return raw_scope, marking_period


def _attendance_context(student, classroom):
    qs = AttendanceRecord.objects.filter(student=student, session__classroom=classroom)
    present = qs.filter(status=AttendanceRecord.Status.PRESENT).count()
    late = qs.filter(status=AttendanceRecord.Status.LATE).count()
    absent = qs.filter(status=AttendanceRecord.Status.ABSENT).count()
    excused = qs.filter(status=AttendanceRecord.Status.EXCUSED).count()
    total = present + late + absent + excused
    if total > 0:
        pct = (Decimal(present + late) / Decimal(total)) * Decimal("100")
        rate = f"{pct.quantize(Decimal('0.1'))}%"
    elif student.attendance_pct is not None:
        rate = f"{Decimal(student.attendance_pct):.1f}%"
    else:
        rate = "—"
    return {
        "present": present,
        "late": late,
        "absent": absent,
        "excused": excused,
        "rate": rate,
    }


def _resolve_classroom_for_student(student, academic_year_id=None):
    classroom = student.current_classroom
    if classroom is not None and (
        academic_year_id is None or classroom.academic_year_id == academic_year_id
    ):
        return classroom
    entry = (
        GradeEntry.objects.filter(student=student)
        .select_related("classroom__campus", "classroom__academic_year", "classroom__homeroom_teacher")
        .order_by("-classroom__academic_year__label")
        .first()
    )
    if entry is not None:
        return entry.classroom
    return classroom


def render_student_report_card_pdf_bytes(
    student,
    classroom,
    config,
    *,
    scope=ReportExportJob.Scope.ANNUAL,
    marking_period=None,
    locked_only=False,
):
    """Render a student's Liberian report card PDF and return raw bytes."""
    assignments = list(
        ClassSubjectAssignment.objects.filter(classroom=classroom)
        .select_related("subject")
        .order_by("subject__sort_order", "subject__name")
    )
    periods = {
        p.code: p
        for p in MarkingPeriod.objects.filter(academic_year_id=classroom.academic_year_id)
    }
    entries_qs = GradeEntry.objects.filter(
        student=student, classroom=classroom
    ).select_related("marking_period", "subject")
    if locked_only:
        entries_qs = entries_qs.filter(marking_period__is_locked=True)

    entries_by_sub_code = {}
    remarks_by_sub = {}
    for entry in entries_qs:
        entries_by_sub_code[(entry.subject_id, entry.marking_period.code)] = entry.score
        if marking_period is not None and entry.marking_period_id == marking_period.pk:
            remarks_by_sub[entry.subject_id] = entry.teacher_remark
        elif entry.teacher_remark and entry.subject_id not in remarks_by_sub:
            remarks_by_sub[entry.subject_id] = entry.teacher_remark

    subject_summaries = {}
    term_summary = None
    if not locked_only:
        subject_summaries = {
            row.subject_id: row
            for row in SubjectSummary.objects.filter(student=student, classroom=classroom)
        }
        term_summary = TermSummary.objects.filter(student=student, classroom=classroom).first()

    subject_rows = []
    sem1_vals = []
    sem2_vals = []
    yearly_vals = []

    for assignment in assignments:
        sub = assignment.subject
        scores = {
            code: entries_by_sub_code.get((sub.pk, code))
            for code in grading.PERIOD_CODES
        }
        if locked_only:
            sem1 = (
                grading.semester_average(
                    scores,
                    grading.SEM1_CODES,
                    config.marking_period_weight,
                    config.semester_exam_weight,
                )
                if any(scores.get(c) is not None for c in grading.SEM1_CODES)
                else None
            )
            sem2 = (
                grading.semester_average(
                    scores,
                    grading.SEM2_CODES,
                    config.marking_period_weight,
                    config.semester_exam_weight,
                )
                if any(scores.get(c) is not None for c in grading.SEM2_CODES)
                else None
            )
            yearly = grading.yearly_average(sem1, sem2)
            standing_avg = yearly if yearly is not None else (sem1 if sem1 is not None else sem2)
            standing_code = grading._standing_for(
                standing_avg, config.pass_threshold, config.honor_roll_threshold
            )
            standing = grading.STANDING_LABEL.get(standing_code) if standing_code else None
            rank = None
        else:
            summary = subject_summaries.get(sub.pk)
            sem1 = summary.sem1_avg if summary else None
            sem2 = summary.sem2_avg if summary else None
            yearly = summary.yearly_avg if summary else None
            rank = summary.rank if summary else None
            standing = (
                grading.STANDING_LABEL.get(summary.standing, summary.standing)
                if summary and summary.standing
                else None
            )

        if sem1 is not None:
            sem1_vals.append(sem1)
        if sem2 is not None:
            sem2_vals.append(sem2)
        if yearly is not None:
            yearly_vals.append(yearly)

        period_score = (
            scores.get(marking_period.code) if marking_period is not None else None
        )
        subject_rows.append(
            {
                "subject_name": sub.name,
                "P1": _fmt_score(scores.get("P1")),
                "P2": _fmt_score(scores.get("P2")),
                "P3": _fmt_score(scores.get("P3")),
                "SEM1_EXAM": _fmt_score(scores.get("SEM1_EXAM")),
                "P4": _fmt_score(scores.get("P4")),
                "P5": _fmt_score(scores.get("P5")),
                "P6": _fmt_score(scores.get("P6")),
                "SEM2_EXAM": _fmt_score(scores.get("SEM2_EXAM")),
                "period_score": _fmt_score(period_score),
                "sem1_avg": _fmt_score(sem1),
                "sem2_avg": _fmt_score(sem2),
                "yearly_avg": _fmt_score(yearly),
                "rank": f"#{rank}" if rank else "—",
                "standing": standing,
                "remark": remarks_by_sub.get(sub.pk) or "—",
            }
        )

    if locked_only:
        overall_sem1 = (
            grading._quantize(sum(sem1_vals) / Decimal(len(sem1_vals))) if sem1_vals else None
        )
        overall_sem2 = (
            grading._quantize(sum(sem2_vals) / Decimal(len(sem2_vals))) if sem2_vals else None
        )
        overall_yearly = (
            grading._quantize(sum(yearly_vals) / Decimal(len(yearly_vals)))
            if yearly_vals
            else None
        )
        class_rank = None
        display_overall = (
            overall_yearly
            if overall_yearly is not None
            else (overall_sem1 if overall_sem1 is not None else overall_sem2)
        )
        standing_code = grading._standing_for(
            display_overall, config.pass_threshold, config.honor_roll_threshold
        )
        class_standing = grading.STANDING_LABEL.get(standing_code) if standing_code else None
    else:
        overall_sem1 = term_summary.sem1_avg if term_summary else None
        overall_sem2 = term_summary.sem2_avg if term_summary else None
        overall_yearly = term_summary.yearly_avg if term_summary else None
        class_rank = term_summary.rank if term_summary else None
        class_standing = (
            grading.STANDING_LABEL.get(term_summary.standing, term_summary.standing)
            if term_summary and term_summary.standing
            else None
        )
        display_overall = (
            overall_yearly
            if overall_yearly is not None
            else (overall_sem1 if overall_sem1 is not None else overall_sem2)
        )

    scope_label = SCOPE_LABELS.get(scope, "Report Card")
    if scope == ReportExportJob.Scope.PERIOD and marking_period is not None:
        scope_label = f"{grading.PERIOD_COLUMN_LABEL.get(marking_period.code, marking_period.code)} Report Card"

    conduct_notes = [
        {
            "note_type_label": row.get_note_type_display(),
            "severity_label": row.get_severity_display(),
            "description": row.description,
        }
        for row in ConductNote.objects.filter(student=student).order_by("-created_at")[:4]
    ]

    homeroom_name = (
        classroom.homeroom_teacher.display_name or classroom.homeroom_teacher.email
        if classroom.homeroom_teacher_id
        else "Unassigned"
    )
    if classroom.homeroom_teacher_id and hasattr(classroom.homeroom_teacher, "demo_staff"):
        homeroom_name = classroom.homeroom_teacher.demo_staff.full_name

    masked_unlocked = locked_only and any(not p.is_locked for p in periods.values())

    html = render_to_string(
        "demo/reports/report_card.html",
        {
            "school_name": config.school_name,
            "moe_code": config.moe_registration_code,
            "campus_name": classroom.campus.name,
            "campus_address": classroom.campus.address,
            "academic_year_label": classroom.academic_year.label,
            "scope": scope,
            "scope_label": scope_label,
            "period_label": (
                grading.PERIOD_COLUMN_LABEL.get(marking_period.code, marking_period.code)
                if marking_period
                else "Score"
            ),
            "student_name": student.full_name,
            "student_code": student.student_code,
            "classroom_name": classroom.display_name,
            "session_label": classroom.get_session_display(),
            "homeroom_teacher_name": homeroom_name,
            "principal_name": _principal_name(),
            "class_rank": class_rank,
            "class_standing": class_standing,
            "overall_display_avg": _fmt_score(display_overall) if display_overall is not None else None,
            "overall_sem1_avg": _fmt_score(overall_sem1),
            "overall_sem2_avg": _fmt_score(overall_sem2),
            "overall_yearly_avg": _fmt_score(overall_yearly),
            "subject_rows": subject_rows,
            "attendance": _attendance_context(student, classroom),
            "conduct_notes": conduct_notes,
            "pass_threshold": f"{Decimal(config.pass_threshold):.0f}",
            "honor_roll_threshold": f"{Decimal(config.honor_roll_threshold):.0f}",
            "marking_period_weight": f"{Decimal(config.marking_period_weight):.0f}",
            "semester_exam_weight": f"{Decimal(config.semester_exam_weight):.0f}",
            "issued_date": timezone.localdate().isoformat(),
            "masked_unlocked": masked_unlocked,
        },
    )
    return HTML(string=html).write_pdf()


def build_student_report_card_pdf(student_id, query_params, memberships, actor):
    student = (
        Student.objects.select_related(
            "campus",
            "current_classroom__campus",
            "current_classroom__academic_year",
            "current_classroom__homeroom_teacher",
        )
        .filter(pk=student_id)
        .first()
    )
    if student is None:
        raise NotFound()

    _assert_student_access(student, memberships, actor=actor)
    config = _config()

    classroom = _resolve_classroom_for_student(student)
    if classroom is None:
        _invalid("student", "Student is not assigned to a classroom.")

    scope, marking_period = _resolve_scope(query_params, classroom.academic_year_id)
    _assert_clearance_for_portal(student, config, memberships, marking_period=marking_period)

    roles = _roles(memberships)
    locked_only = not _is_internal_staff(roles)

    if locked_only:
        _assert_published_scope(classroom.academic_year_id, scope, marking_period)

    pdf_bytes = render_student_report_card_pdf_bytes(
        student,
        classroom,
        config,
        scope=scope,
        marking_period=marking_period,
        locked_only=locked_only,
    )
    _audit_report(
        actor=actor,
        memberships=memberships,
        action="report_card_download",
        entity_type="Student",
        entity_id=student.pk,
        headline=f"Downloaded report card PDF for {student.full_name} ({scope})",
        campus_id=student.campus_id,
    )
    filename = f"{student.student_code}-{slugify(student.full_name)}-report-card.pdf"
    return pdf_bytes, filename


def build_student_transcript_pdf(student_id, memberships, actor):
    student = (
        Student.objects.select_related(
            "campus",
            "current_classroom__grade_level",
            "current_classroom__academic_year",
            "current_classroom__campus",
        )
        .filter(pk=student_id)
        .first()
    )
    if student is None:
        raise NotFound()

    _assert_student_access(student, memberships, actor=actor)
    config = _config()

    classroom_ids = set(
        SubjectSummary.objects.filter(
            student=student, classroom__grade_level__name__in=SENIOR_HIGH_GRADES
        ).values_list("classroom_id", flat=True)
    )
    classroom_ids.update(
        GradeEntry.objects.filter(
            student=student, classroom__grade_level__name__in=SENIOR_HIGH_GRADES
        ).values_list("classroom_id", flat=True)
    )
    if (
        student.current_classroom_id
        and student.current_classroom.grade_level.name in SENIOR_HIGH_GRADES
    ):
        classroom_ids.add(student.current_classroom_id)

    if not classroom_ids:
        _invalid(
            "student",
            "Cumulative transcripts are available for Senior High (Grades 10–12) students.",
        )

    classrooms = list(
        Classroom.objects.filter(pk__in=classroom_ids)
        .select_related("grade_level", "academic_year", "campus")
        .order_by("grade_level__sort_order", "academic_year__label")
    )

    roles = _roles(memberships)
    locked_only = not _is_internal_staff(roles)

    year_blocks = []
    recorded_grade_names = set()
    all_yearly_values = []
    total_subjects_count = 0

    for classroom in classrooms:
        recorded_grade_names.add(classroom.grade_level.name)
        assignments = list(
            ClassSubjectAssignment.objects.filter(classroom=classroom)
            .select_related("subject")
            .order_by("subject__sort_order", "subject__name")
        )
        entries_qs = GradeEntry.objects.filter(
            student=student, classroom=classroom
        ).select_related("marking_period")
        if locked_only:
            entries_qs = entries_qs.filter(marking_period__is_locked=True)

        entries_by_sub_code = {
            (e.subject_id, e.marking_period.code): e.score for e in entries_qs
        }
        summaries = (
            {}
            if locked_only
            else {
                row.subject_id: row
                for row in SubjectSummary.objects.filter(student=student, classroom=classroom)
            }
        )
        term_summary = (
            None
            if locked_only
            else TermSummary.objects.filter(student=student, classroom=classroom).first()
        )

        subject_rows = []
        block_yearly = []
        for assignment in assignments:
            sub = assignment.subject
            if locked_only:
                scores = {
                    code: entries_by_sub_code.get((sub.pk, code))
                    for code in grading.PERIOD_CODES
                }
                sem1 = (
                    grading.semester_average(
                        scores,
                        grading.SEM1_CODES,
                        config.marking_period_weight,
                        config.semester_exam_weight,
                    )
                    if any(scores.get(c) is not None for c in grading.SEM1_CODES)
                    else None
                )
                sem2 = (
                    grading.semester_average(
                        scores,
                        grading.SEM2_CODES,
                        config.marking_period_weight,
                        config.semester_exam_weight,
                    )
                    if any(scores.get(c) is not None for c in grading.SEM2_CODES)
                    else None
                )
                yearly = grading.yearly_average(sem1, sem2)
                standing_avg = yearly if yearly is not None else (sem1 if sem1 is not None else sem2)
                standing_code = grading._standing_for(
                    standing_avg, config.pass_threshold, config.honor_roll_threshold
                )
                standing = grading.STANDING_LABEL.get(standing_code) if standing_code else "—"
            else:
                row = summaries.get(sub.pk)
                sem1 = row.sem1_avg if row else None
                sem2 = row.sem2_avg if row else None
                yearly = row.yearly_avg if row else None
                standing = (
                    grading.STANDING_LABEL.get(row.standing, row.standing)
                    if row and row.standing
                    else "—"
                )

            if yearly is not None:
                block_yearly.append(yearly)
                all_yearly_values.append(yearly)
            total_subjects_count += 1
            subject_rows.append(
                {
                    "subject_name": sub.name,
                    "sem1_avg": _fmt_score(sem1),
                    "sem2_avg": _fmt_score(sem2),
                    "yearly_avg": _fmt_score(yearly),
                    "standing": standing,
                }
            )

        if locked_only:
            overall_yearly = (
                grading._quantize(sum(block_yearly) / Decimal(len(block_yearly)))
                if block_yearly
                else None
            )
            standing_code = grading._standing_for(
                overall_yearly, config.pass_threshold, config.honor_roll_threshold
            )
            class_standing = grading.STANDING_LABEL.get(standing_code, "—") if standing_code else "—"
            class_rank = "—"
        else:
            overall_yearly = term_summary.yearly_avg if term_summary else None
            class_rank = f"#{term_summary.rank}" if term_summary and term_summary.rank else "—"
            class_standing = (
                grading.STANDING_LABEL.get(term_summary.standing, term_summary.standing)
                if term_summary and term_summary.standing
                else "—"
            )

        year_blocks.append(
            {
                "grade_name": classroom.grade_level.name,
                "academic_year_label": classroom.academic_year.label,
                "classroom_name": classroom.display_name,
                "overall_yearly_avg": f"{_fmt_score(overall_yearly)}%" if overall_yearly is not None else "—",
                "class_rank": class_rank,
                "class_standing": class_standing,
                "subjects": subject_rows,
            }
        )

    missing_grades = [g for g in SENIOR_HIGH_GRADES if g not in recorded_grade_names]
    missing_grade_note = (
        f"Note: No school records on file for {', '.join(missing_grades)}."
        if missing_grades
        else ""
    )
    cumulative = (
        f"{grading._quantize(sum(all_yearly_values) / Decimal(len(all_yearly_values))):.2f}%"
        if all_yearly_values
        else "—"
    )

    waec = WaecCandidate.objects.filter(student=student).first()
    html = render_to_string(
        "demo/reports/transcript.html",
        {
            "school_name": config.school_name,
            "moe_code": config.moe_registration_code,
            "campus_name": student.campus.name,
            "issued_date": timezone.localdate().isoformat(),
            "student_name": student.full_name,
            "student_code": student.student_code,
            "date_of_birth": student.date_of_birth.isoformat() if student.date_of_birth else "—",
            "status_label": student.get_status_display(),
            "current_classroom_name": (
                student.current_classroom.display_name if student.current_classroom else "—"
            ),
            "waec_candidate_number": (waec.candidate_number or "Pending") if waec else "N/A",
            "waec_readiness_label": waec.get_readiness_status_display() if waec else "N/A",
            "missing_grade_note": missing_grade_note,
            "year_blocks": year_blocks,
            "cumulative_avg": cumulative,
            "recorded_years_count": len(recorded_grade_names),
            "total_subjects_count": total_subjects_count,
            "pass_threshold": f"{Decimal(config.pass_threshold):.0f}",
            "honor_roll_threshold": f"{Decimal(config.honor_roll_threshold):.0f}",
            "registrar_name": _registrar_name(),
            "principal_name": _principal_name(),
        },
    )
    pdf_bytes = HTML(string=html).write_pdf()
    _audit_report(
        actor=actor,
        memberships=memberships,
        action="transcript_download",
        entity_type="Student",
        entity_id=student.pk,
        headline=f"Downloaded Senior High transcript PDF for {student.full_name}",
        campus_id=student.campus_id,
    )
    filename = f"{student.student_code}-{slugify(student.full_name)}-transcript.pdf"
    return pdf_bytes, filename


def _resolve_classroom_grade_sheet_data(classroom_id, query_params, memberships):
    subject_id = query_params.get("subject_id")
    if subject_id and str(subject_id).upper() != "ALL":
        period_id = query_params.get("marking_period_id")
        classroom = Classroom.objects.select_related("academic_year", "campus").filter(pk=classroom_id).first()
        if classroom is None:
            raise NotFound()
        if not period_id:
            config = _config()
            if (
                config.active_marking_period_id
                and config.active_marking_period.academic_year_id == classroom.academic_year_id
            ):
                period_id = str(config.active_marking_period_id)
            else:
                first_period = (
                    MarkingPeriod.objects.filter(academic_year_id=classroom.academic_year_id)
                    .order_by("code")
                    .first()
                )
                if first_period is None:
                    _invalid("marking_period_id", "No marking periods found.")
                period_id = str(first_period.pk)
        data = grading.get_sheet(
            {
                "classroom_id": str(classroom_id),
                "subject_id": str(subject_id),
                "marking_period_id": str(period_id),
            },
            memberships,
        )
        return "subject", data
    data = grading.get_matrix({"classroom_id": str(classroom_id)}, memberships)
    return "matrix", data


def build_class_grade_sheet_csv(classroom_id, query_params, memberships, actor):
    mode, data = _resolve_classroom_grade_sheet_data(classroom_id, query_params, memberships)
    classroom = Classroom.objects.filter(pk=classroom_id).first()
    output = io.StringIO()
    writer = csv.writer(output)
    if mode == "subject":
        writer.writerow(
            [
                "Student ID",
                "Student Name",
                "P1",
                "P2",
                "P3",
                "Sem 1 Exam",
                "P4",
                "P5",
                "P6",
                "Sem 2 Exam",
                "Sub Sem 1",
                "Sub Sem 2",
                "Sub Yearly",
                "Sub Rank",
                "Sub Standing",
                "Overall Yearly",
                "Class Rank",
                "Class Standing",
                "Remark",
            ]
        )
        for row in data["rows"]:
            scores = row["scores"]
            writer.writerow(
                [
                    row["student_code"],
                    row["full_name"],
                    scores["P1"] if scores["P1"] is not None else "",
                    scores["P2"] if scores["P2"] is not None else "",
                    scores["P3"] if scores["P3"] is not None else "",
                    scores["SEM1_EXAM"] if scores["SEM1_EXAM"] is not None else "",
                    scores["P4"] if scores["P4"] is not None else "",
                    scores["P5"] if scores["P5"] is not None else "",
                    scores["P6"] if scores["P6"] is not None else "",
                    scores["SEM2_EXAM"] if scores["SEM2_EXAM"] is not None else "",
                    row["subject_sem1_avg"] if row["subject_sem1_avg"] is not None else "",
                    row["subject_sem2_avg"] if row["subject_sem2_avg"] is not None else "",
                    row["subject_yearly_avg"] if row["subject_yearly_avg"] is not None else "",
                    row["subject_rank"] or "",
                    row["subject_standing"] or "",
                    row["overall_yearly_avg"] if row["overall_yearly_avg"] is not None else "",
                    row["class_rank"] or "",
                    row["class_standing"] or "",
                    row["teacher_remark"] or "",
                ]
            )
        filename = f"{slugify(data['classroom_name'])}-{slugify(data['subject_name'])}-grade-sheet.csv"
    else:
        subjects = data["subjects"]
        writer.writerow(
            [
                "Student ID",
                "Student Name",
                *[sub["name"] for sub in subjects],
                "Overall Sem 1",
                "Overall Sem 2",
                "Overall Yearly",
                "Class Rank",
                "Standing",
            ]
        )
        for row in data["rows"]:
            writer.writerow(
                [
                    row["student_code"],
                    row["full_name"],
                    *[
                        row["subjects"][sub["id"]]["weighted_avg"]
                        if row["subjects"][sub["id"]]["weighted_avg"] is not None
                        else ""
                        for sub in subjects
                    ],
                    row["overall_sem1_avg"] if row["overall_sem1_avg"] is not None else "",
                    row["overall_sem2_avg"] if row["overall_sem2_avg"] is not None else "",
                    row["overall_yearly_avg"] if row["overall_yearly_avg"] is not None else "",
                    row["class_rank"] or "",
                    row["class_standing"] or "",
                ]
            )
        filename = f"{slugify(data['classroom_name'])}-all-subjects-grade-sheet.csv"

    _audit_report(
        actor=actor,
        memberships=memberships,
        action="grade_sheet_csv_download",
        entity_type="Classroom",
        entity_id=classroom_id,
        headline=f"Exported grade sheet CSV for {data['classroom_name']}",
        campus_id=classroom.campus_id if classroom else None,
    )
    return output.getvalue().encode("utf-8"), filename


def build_class_grade_sheet_pdf(classroom_id, query_params, memberships, actor):
    mode, data = _resolve_classroom_grade_sheet_data(classroom_id, query_params, memberships)
    classroom = (
        Classroom.objects.select_related("campus", "academic_year")
        .filter(pk=classroom_id)
        .first()
    )
    config = _config()

    def fmt(val):
        return "—" if val is None else f"{Decimal(str(val)):.2f}"

    if mode == "subject":
        rows = [
            {
                "student_code": row["student_code"],
                "full_name": row["full_name"],
                "P1": fmt(row["scores"]["P1"]),
                "P2": fmt(row["scores"]["P2"]),
                "P3": fmt(row["scores"]["P3"]),
                "SEM1_EXAM": fmt(row["scores"]["SEM1_EXAM"]),
                "P4": fmt(row["scores"]["P4"]),
                "P5": fmt(row["scores"]["P5"]),
                "P6": fmt(row["scores"]["P6"]),
                "SEM2_EXAM": fmt(row["scores"]["SEM2_EXAM"]),
                "sub_sem1": fmt(row["subject_sem1_avg"]),
                "sub_sem2": fmt(row["subject_sem2_avg"]),
                "sub_yearly": fmt(row["subject_yearly_avg"]),
                "sub_rank": f"#{row['subject_rank']}" if row["subject_rank"] else "—",
                "overall_yearly": fmt(row["overall_yearly_avg"]),
                "class_rank": f"#{row['class_rank']}" if row["class_rank"] else "—",
                "class_standing": row["class_standing"] or "—",
            }
            for row in data["rows"]
        ]
        sheet_label = data["subject_name"]
        subjects = []
        filename = f"{slugify(data['classroom_name'])}-{slugify(data['subject_name'])}-grade-sheet.pdf"
    else:
        subjects = data["subjects"]
        rows = [
            {
                "student_code": row["student_code"],
                "full_name": row["full_name"],
                "subject_cells": [
                    fmt(row["subjects"][sub["id"]]["weighted_avg"]) for sub in subjects
                ],
                "overall_sem1": fmt(row["overall_sem1_avg"]),
                "overall_sem2": fmt(row["overall_sem2_avg"]),
                "overall_yearly": fmt(row["overall_yearly_avg"]),
                "class_rank": f"#{row['class_rank']}" if row["class_rank"] else "—",
                "class_standing": row["class_standing"] or "—",
            }
            for row in data["rows"]
        ]
        sheet_label = "All Subjects (Weighted Avg)"
        filename = f"{slugify(data['classroom_name'])}-all-subjects-grade-sheet.pdf"

    html = render_to_string(
        "demo/reports/grade_sheet.html",
        {
            "school_name": config.school_name,
            "moe_code": config.moe_registration_code,
            "classroom_name": data["classroom_name"],
            "campus_name": classroom.campus.name if classroom else "",
            "academic_year_label": classroom.academic_year.label if classroom else "",
            "sheet_label": sheet_label,
            "mode": mode,
            "subjects": subjects,
            "rows": rows,
            "pass_threshold": f"{Decimal(config.pass_threshold):.0f}",
            "honor_roll_threshold": f"{Decimal(config.honor_roll_threshold):.0f}",
            "marking_period_weight": f"{Decimal(config.marking_period_weight):.0f}",
            "semester_exam_weight": f"{Decimal(config.semester_exam_weight):.0f}",
            "issued_date": timezone.localdate().isoformat(),
        },
    )
    pdf_bytes = HTML(string=html).write_pdf()
    _audit_report(
        actor=actor,
        memberships=memberships,
        action="grade_sheet_pdf_download",
        entity_type="Classroom",
        entity_id=classroom_id,
        headline=f"Exported grade sheet PDF for {data['classroom_name']}",
        campus_id=classroom.campus_id if classroom else None,
    )
    return pdf_bytes, filename


def _assert_bulk_access(classroom, memberships):
    roles = _roles(memberships)
    if _is_office(roles):
        return
    if TEACHER in roles:
        user_ids = {row.user_id for row in memberships if row.role == TEACHER}
        if classroom.homeroom_teacher_id in user_ids:
            return
    raise PermissionDenied()


def _job_payload(job):
    download_url = None
    if job.status == ReportExportJob.Status.COMPLETED and job.storage_key:
        download_url = download_url_for_key(
            job.storage_key,
            filename=job.file_name or None,
        )
    return {
        "id": str(job.pk),
        "classroom_id": str(job.classroom_id),
        "classroom_name": job.classroom.display_name,
        "status": job.status,
        "scope": job.scope,
        "marking_period_id": str(job.marking_period_id) if job.marking_period_id else None,
        "total_students": job.total_students,
        "processed_students": job.processed_students,
        "file_name": job.file_name,
        "download_url": download_url,
        "error_message": job.error_message,
        "created_at": job.created_at,
        "completed_at": job.completed_at,
    }


def start_bulk_report_cards_job(classroom_id, payload, memberships, actor):
    classroom = (
        Classroom.objects.select_related("campus", "academic_year", "homeroom_teacher")
        .filter(pk=classroom_id)
        .first()
    )
    if classroom is None:
        raise NotFound()

    _assert_bulk_access(classroom, memberships)
    _config()

    try:
        assert_storage_configured()
        guard_broker_url()
    except Exception as exc:
        raise EnvelopeError(
            503,
            "bulk_export_unavailable",
            str(exc),
        ) from exc

    scope, marking_period = _resolve_scope(payload or {}, classroom.academic_year_id)
    roster_count = Student.objects.filter(
        current_classroom=classroom,
        status__in=grading.ROSTER_STATUSES,
    ).count()

    file_name = (
        f"{slugify(classroom.display_name)}-{slugify(classroom.academic_year.label)}-report-cards.zip"
    )
    job = ReportExportJob.objects.create(
        classroom=classroom,
        academic_year=classroom.academic_year,
        requested_by=actor,
        status=ReportExportJob.Status.PENDING,
        scope=scope,
        marking_period=marking_period,
        total_students=roster_count,
        processed_students=0,
        file_name=file_name,
    )

    from demo.tasks import generate_bulk_report_cards

    transaction.on_commit(lambda: generate_bulk_report_cards.delay(str(job.pk)))
    _audit_report(
        actor=actor,
        memberships=memberships,
        action="bulk_report_cards_start",
        entity_type="ReportExportJob",
        entity_id=job.pk,
        headline=f"Started bulk report card ZIP export for {classroom.display_name}",
        campus_id=classroom.campus_id,
    )
    return _job_payload(job)


def get_report_job_status(job_id, memberships):
    job = (
        ReportExportJob.objects.select_related(
            "classroom__campus",
            "classroom__academic_year",
            "classroom__grade_level",
            "classroom__department",
        )
        .filter(pk=job_id)
        .first()
    )
    if job is None:
        raise NotFound()
    _assert_bulk_access(job.classroom, memberships)
    return _job_payload(job)


def list_report_jobs(query_params, memberships):
    """Return recent bulk report export jobs visible to the signed-in staff member."""
    roles = _roles(memberships)
    qs = ReportExportJob.objects.select_related(
        "classroom__campus",
        "classroom__academic_year",
        "classroom__grade_level",
        "classroom__department",
    ).order_by("-created_at")

    if _is_office(roles):
        campus_ids = {row.campus_id for row in memberships if row.role in STAFF_REPORT_ROLES and row.campus_id}
        has_global_office = any(
            row.role in STAFF_REPORT_ROLES and row.campus_id is None for row in memberships
        )
        if not has_global_office and campus_ids:
            qs = qs.filter(classroom__campus_id__in=campus_ids)
    elif TEACHER in roles:
        user_ids = {row.user_id for row in memberships if row.role == TEACHER}
        qs = qs.filter(classroom__homeroom_teacher_id__in=user_ids)
    else:
        raise PermissionDenied()

    classroom_id = (query_params.get("classroom_id") or "").strip()
    if classroom_id:
        parsed_classroom = _parse_uuid(classroom_id, "classroom_id")
        qs = qs.filter(classroom_id=parsed_classroom)

    raw_limit = (query_params.get("limit") or "").strip()
    try:
        limit = min(25, max(1, int(raw_limit or 10)))
    except (TypeError, ValueError):
        limit = 10

    return [_job_payload(job) for job in qs[:limit]]
