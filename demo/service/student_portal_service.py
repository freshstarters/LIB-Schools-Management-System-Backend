"""Student self-service portal domain queries strictly scoped to the authenticated student."""

from decimal import Decimal

from rest_framework.exceptions import PermissionDenied

from core.helpers.permissions import STUDENT
from demo.models import (
    ClassSubjectAssignment,
    ExamClearance,
    GradeEntry,
    MarkingPeriod,
    Student,
    SubjectSummary,
    TermSummary,
)
from demo.service.communications_service import (
    announcement_payload,
    student_announcements_queryset,
)
from demo.service.finance_read import balance_lrd, clearance_label
from demo.service.portal_read import (
    PERIOD_ORDER,
    SEM1_PERIODS,
    SEM2_PERIODS,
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
    waec_payload,
)

ALLOWED_STUDENT_PORTAL_STATUSES = frozenset(
    {Student.Status.ACTIVE, Student.Status.GRADUATED}
)


def _roles(memberships):
    return {row.role for row in memberships}


def _student_for_actor(memberships, actor):
    if STUDENT not in _roles(memberships):
        raise PermissionDenied("Student portal endpoints are restricted to students.")
    if actor is None:
        raise PermissionDenied()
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
        .filter(user=actor)
        .first()
    )
    if student is None:
        raise PermissionDenied("Student profile was not found for this account.")
    if student.status not in ALLOWED_STUDENT_PORTAL_STATUSES:
        raise PermissionDenied(
            "Portal access is unavailable for withdrawn or inactive student accounts."
        )
    return student


def _student_summary_payload(student, config):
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


def _standing_for(avg_value, config):
    if avg_value is None:
        return None, None
    val = Decimal(str(avg_value))
    if val >= Decimal(config.honor_roll_threshold):
        return SubjectSummary.Standing.HONOR_ROLL, "Honor Roll"
    if val >= Decimal(config.pass_threshold):
        return SubjectSummary.Standing.PASS, "Pass"
    return SubjectSummary.Standing.FAIL, "Fail"


def _compute_semester_avg(mp_scores, exam_score, mp_weight, exam_weight):
    mp_vals = [Decimal(str(v)) for v in mp_scores if v is not None]
    if exam_score is not None and mp_vals:
        mp_avg = sum(mp_vals) / Decimal(len(mp_vals))
        denom = mp_weight + exam_weight
        if denom > 0:
            weighted = (mp_avg * mp_weight + Decimal(str(exam_score)) * exam_weight) / denom
            return round(float(weighted), 2)
    combined = list(mp_vals)
    if exam_score is not None:
        combined.append(Decimal(str(exam_score)))
    if not combined:
        return None
    return round(float(sum(combined) / Decimal(len(combined))), 2)


def _mean_or_none(values):
    clean = [Decimal(str(v)) for v in values if v is not None]
    if not clean:
        return None
    return round(float(sum(clean) / Decimal(len(clean))), 2)


def _published_grades_payload(student, config, year):
    classroom = student.current_classroom
    periods = marking_periods_payload(year)
    locked_codes = {p["code"] for p in periods if p["is_locked"]}
    published_count = len(locked_codes)
    has_unpublished = any(not p["is_locked"] for p in periods)
    all_locked = bool(periods) and not has_unpublished

    sem1_has_locked = any(code in locked_codes for code in SEM1_PERIODS)
    sem2_has_locked = any(code in locked_codes for code in SEM2_PERIODS)

    mp_weight = Decimal(config.marking_period_weight)
    exam_weight = Decimal(config.semester_exam_weight)

    subjects_payload = []
    term_summary = None
    if classroom is not None:
        assignments = list(
            ClassSubjectAssignment.objects.filter(classroom=classroom)
            .select_related("subject", "teacher")
            .order_by("subject__sort_order", "subject__name")
        )
        # Strictly exclude unlocked/draft marking periods.
        locked_entries = list(
            GradeEntry.objects.filter(
                student=student,
                classroom=classroom,
                marking_period__is_locked=True,
            ).select_related("subject", "marking_period")
        )
        entry_by_subj_code = {
            (entry.subject_id, entry.marking_period.code): entry
            for entry in locked_entries
        }
        stored_summaries = (
            {
                row.subject_id: row
                for row in SubjectSummary.objects.filter(student=student, classroom=classroom)
            }
            if all_locked
            else {}
        )

        seen_subject_ids = set()
        ordered_subjects = []
        for assignment in assignments:
            seen_subject_ids.add(assignment.subject_id)
            ordered_subjects.append((assignment.subject, assignment.teacher))
        for entry in locked_entries:
            if entry.subject_id not in seen_subject_ids:
                seen_subject_ids.add(entry.subject_id)
                ordered_subjects.append((entry.subject, None))

        sem1_avgs = []
        sem2_avgs = []
        yearly_avgs = []
        for subject, teacher in ordered_subjects:
            scores = {}
            remarks = []
            for code in PERIOD_ORDER:
                if code in locked_codes:
                    entry = entry_by_subj_code.get((subject.pk, code))
                    scores[code] = float(entry.score) if entry is not None else None
                    if entry is not None and entry.teacher_remark:
                        remarks.append({"period": code, "remark": entry.teacher_remark})
                else:
                    scores[code] = None

            sem1_avg = _compute_semester_avg(
                [scores.get("P1"), scores.get("P2"), scores.get("P3")],
                scores.get("SEM1_EXAM"),
                mp_weight,
                exam_weight,
            )
            sem2_avg = _compute_semester_avg(
                [scores.get("P4"), scores.get("P5"), scores.get("P6")],
                scores.get("SEM2_EXAM"),
                mp_weight,
                exam_weight,
            )
            yearly_avg = _mean_or_none([sem1_avg, sem2_avg])
            if sem1_avg is not None:
                sem1_avgs.append(sem1_avg)
            if sem2_avg is not None:
                sem2_avgs.append(sem2_avg)
            if yearly_avg is not None:
                yearly_avgs.append(yearly_avg)

            standing, standing_label = _standing_for(yearly_avg, config)
            ss = stored_summaries.get(subject.pk)
            subjects_payload.append(
                {
                    "subject_id": str(subject.pk),
                    "subject_code": subject.code,
                    "subject_name": subject.name,
                    "teacher_name": teacher.display_name if teacher else None,
                    "scores": scores,
                    "sem1_avg": sem1_avg,
                    "sem2_avg": sem2_avg,
                    "yearly_avg": yearly_avg,
                    "rank": ss.rank if all_locked and ss is not None else None,
                    "standing": standing,
                    "standing_label": standing_label,
                    "remarks": remarks,
                }
            )

        overall_sem1 = _mean_or_none(sem1_avgs)
        overall_sem2 = _mean_or_none(sem2_avgs)
        overall_yearly = _mean_or_none(yearly_avgs)
        overall_standing, overall_standing_label = _standing_for(overall_yearly, config)
        stored_term = (
            TermSummary.objects.filter(student=student, classroom=classroom).first()
            if all_locked
            else None
        )
        if overall_sem1 is not None or overall_sem2 is not None or overall_yearly is not None:
            term_summary = {
                "sem1_avg": overall_sem1,
                "sem2_avg": overall_sem2,
                "yearly_avg": overall_yearly,
                "rank": stored_term.rank if all_locked and stored_term is not None else None,
                "standing": overall_standing,
                "standing_label": overall_standing_label,
            }

    return {
        "academic_year": year.label if year else None,
        "pass_threshold": float(config.pass_threshold),
        "honor_roll_threshold": float(config.honor_roll_threshold),
        "periods": periods,
        "published_period_count": published_count,
        "has_unpublished_periods": has_unpublished,
        "all_periods_locked": all_locked,
        "published_scopes": {
            "annual": published_count > 0,
            "semester_1": sem1_has_locked,
            "semester_2": sem2_has_locked,
            "period": published_count > 0,
        },
        "term_summary": term_summary,
        "subjects": subjects_payload,
        "report_card": report_card_gate(student, config),
    }


def get_student_portal_me(memberships, actor):
    student = _student_for_actor(memberships, actor)
    config = get_school_config()
    year = active_academic_year(config)

    summary = _student_summary_payload(student, config)
    attendance_summary, attendance_records = student_attendance_summary_and_records(
        student, limit=120
    )
    grades = _published_grades_payload(student, config, year)
    waec = waec_payload(student, year)
    timetable = student_timetable_payload(student)
    library = student_library_payload(student)
    fees = student_fees_payload(student, config)
    transport = student_transport_payload(student, year)
    bus_summary = student_bus_summary(student, year)
    library_counts = student_library_counts(student)
    conduct = recent_conduct_payload(student)

    announcements_qs = student_announcements_queryset(student).order_by(
        "-published_at", "-created_at"
    )[:50]
    announcements = [announcement_payload(row) for row in announcements_qs]

    return {
        "school": school_meta_payload(config, year),
        "student": summary,
        "overview": {
            "term_summary": grades["term_summary"],
            "attendance": student_attendance_counts(student),
            "report_card": grades["report_card"],
            "bus_assignment": bus_summary,
            "library": library_counts,
            "recent_conduct": conduct,
            "announcements_count": len(announcements),
            "lrd_per_usd": float(config.lrd_per_usd),
        },
        "timetable": timetable,
        "attendance": {
            "summary": attendance_summary,
            "records": attendance_records,
        },
        "grades": grades,
        "waec": waec,
        "library": library,
        "fees": fees,
        "transport": transport,
        "announcements": announcements,
    }
