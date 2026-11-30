"""Liberian weighted gradebook, ranks, locks, and audit writes."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.idempotency import parse_timestamp
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.service.audit_service import write_audit_event
from demo.models import (
    ClassSubjectAssignment,
    Classroom,
    GradeEntry,
    MarkingPeriod,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    Subject,
    SubjectSummary,
    TermSummary,
)

TWOPLACES = Decimal("0.01")
HUNDRED = Decimal("100")
ZERO = Decimal("0")

SEM1_CODES = ("P1", "P2", "P3", "SEM1_EXAM")
SEM2_CODES = ("P4", "P5", "P6", "SEM2_EXAM")
PERIOD_CODES = SEM1_CODES + SEM2_CODES

PERIOD_COLUMN_LABEL = {
    "P1": "P1",
    "P2": "P2",
    "P3": "P3",
    "SEM1_EXAM": "Sem 1 Exam",
    "P4": "P4",
    "P5": "P5",
    "P6": "P6",
    "SEM2_EXAM": "Sem 2 Exam",
}

STANDING_LABEL = {
    SubjectSummary.Standing.HONOR_ROLL: "Honor Roll",
    SubjectSummary.Standing.PASS: "Pass",
    SubjectSummary.Standing.FAIL: "Fail",
}

READ_ROLES = frozenset(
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
WRITE_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION, TEACHER})
LOCK_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION})
OFFICE_WRITE = frozenset({PRINCIPAL, VP_INSTRUCTION})
ROSTER_STATUSES = frozenset(
    {
        Student.Status.ACTIVE,
        Student.Status.HONOR_ROLL,
        Student.Status.AT_RISK,
    }
)


def _roles(memberships):
    return {row.role for row in memberships}


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _money(value):
    if value is None:
        return None
    return float(Decimal(value).quantize(TWOPLACES))


def _quantize(value):
    return value.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _config():
    config = SchoolConfig.objects.select_related(
        "academic_year",
        "active_marking_period",
    ).first()
    if config is None:
        raise EnvelopeError(
            503,
            "school_config_missing",
            "School grading settings are not configured.",
        )
    return config


def _standing_for(avg, pass_threshold, honor_threshold):
    if avg is None:
        return None
    if avg >= honor_threshold:
        return SubjectSummary.Standing.HONOR_ROLL
    if avg >= pass_threshold:
        return SubjectSummary.Standing.PASS
    return SubjectSummary.Standing.FAIL


def _rank_value(yearly, sem1, sem2):
    if yearly is not None:
        return yearly
    if sem1 is not None:
        return sem1
    if sem2 is not None:
        return sem2
    return ZERO


def competition_ranks(values):
    """Return competition ranks for a list of Decimal values (higher is better)."""
    ordered = sorted(enumerate(values), key=lambda item: item[1], reverse=True)
    ranks = [None] * len(values)
    place = 1
    index = 0
    while index < len(ordered):
        value = ordered[index][1]
        tie_end = index
        while tie_end + 1 < len(ordered) and ordered[tie_end + 1][1] == value:
            tie_end += 1
        for position in range(index, tie_end + 1):
            ranks[ordered[position][0]] = place
        place = tie_end + 2
        index = tie_end + 1
    return ranks


def semester_average(scores_by_code, codes, marking_weight, exam_weight):
    """Return a quantized semester average over entered components, or None if unstarted."""
    period_codes = codes[:3]
    exam_code = codes[3]
    period_present = [
        scores_by_code[code]
        for code in period_codes
        if scores_by_code.get(code) is not None
    ]
    exam = scores_by_code.get(exam_code)
    if not period_present and exam is None:
        return None
    if period_present and exam is not None:
        period_mean = sum(period_present) / Decimal(len(period_present))
        raw = period_mean * (marking_weight / HUNDRED) + exam * (exam_weight / HUNDRED)
        return _quantize(raw)
    if period_present:
        return _quantize(sum(period_present) / Decimal(len(period_present)))
    return _quantize(exam)


def yearly_average(sem1, sem2):
    if sem1 is None or sem2 is None:
        return None
    return _quantize((sem1 + sem2) / Decimal(2))


def _roster_qs(classroom):
    return (
        Student.objects.filter(
            current_classroom=classroom,
            status__in=ROSTER_STATUSES,
        )
        .select_related("campus", "current_classroom")
        .order_by("student_code")
    )


def _linked_student_ids(memberships):
    user_ids = {row.user_id for row in memberships if row.role == PARENT}
    if not user_ids:
        return set()
    return set(
        StudentGuardianLink.objects.filter(guardian__user_id__in=user_ids).values_list(
            "student_id", flat=True
        )
    )


def _own_student_ids(memberships):
    user_ids = {row.user_id for row in memberships if row.role == STUDENT}
    if not user_ids:
        return set()
    return set(Student.objects.filter(user_id__in=user_ids).values_list("pk", flat=True))


def _teacher_user_ids(memberships):
    return {row.user_id for row in memberships if row.role == TEACHER}


def _assignment(classroom, subject):
    return (
        ClassSubjectAssignment.objects.filter(classroom=classroom, subject=subject)
        .select_related("teacher")
        .first()
    )


def _can_read_subject(classroom, subject, memberships):
    roles = _roles(memberships)
    if roles.intersection({PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS}):
        return True
    if PARENT in roles or STUDENT in roles:
        return True
    if TEACHER not in roles:
        return False
    user_ids = _teacher_user_ids(memberships)
    if classroom.homeroom_teacher_id in user_ids:
        return True
    assignment = _assignment(classroom, subject)
    return assignment is not None and assignment.teacher_id in user_ids


def _can_write_subject(classroom, subject, memberships):
    roles = _roles(memberships)
    if roles.intersection(OFFICE_WRITE):
        return True
    if TEACHER not in roles:
        return False
    assignment = _assignment(classroom, subject)
    if assignment is None or assignment.teacher_id is None:
        return False
    return assignment.teacher_id in _teacher_user_ids(memberships)


def _can_lock(memberships):
    return bool(_roles(memberships).intersection(LOCK_ROLES))


def _assert_read_subject(classroom, subject, memberships):
    if not _can_read_subject(classroom, subject, memberships):
        raise PermissionDenied()


def _assert_write_subject(classroom, subject, memberships):
    if not _can_write_subject(classroom, subject, memberships):
        raise PermissionDenied()


def _assert_lock(memberships):
    if not _can_lock(memberships):
        raise PermissionDenied()


def _period_map(academic_year_id):
    rows = MarkingPeriod.objects.filter(academic_year_id=academic_year_id)
    return {row.code: row for row in rows}


def _scores_for_student(entries_by_student_period, student_id, period_by_code):
    scores = {}
    for code in PERIOD_CODES:
        period = period_by_code.get(code)
        if period is None:
            continue
        entry = entries_by_student_period.get((student_id, period.pk))
        if entry is not None:
            scores[code] = entry.score
    return scores


def _audit(
    *,
    actor,
    memberships,
    action,
    entity_type,
    entity_id,
    before_json=None,
    after_json=None,
    headline="",
    campus_id=None,
):
    roles = _roles(memberships)
    role = ""
    for candidate in (
        PRINCIPAL,
        VP_INSTRUCTION,
        REGISTRAR,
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
        module="gradebook",
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        before_json=before_json,
        after_json=after_json,
        headline=headline,
    )


def _apply_status(student, standing, *, actor, memberships):
    if student.status in {Student.Status.WITHDRAWN, Student.Status.GRADUATED}:
        return
    if standing is None:
        return
    mapping = {
        SubjectSummary.Standing.HONOR_ROLL: Student.Status.HONOR_ROLL,
        SubjectSummary.Standing.PASS: Student.Status.ACTIVE,
        SubjectSummary.Standing.FAIL: Student.Status.AT_RISK,
    }
    new_status = mapping[standing]
    if student.status == new_status:
        return
    before = student.status
    student.status = new_status
    student.save(update_fields=["status", "updated_at"])
    _audit(
        actor=actor,
        memberships=memberships,
        action="status_change",
        entity_type="Student",
        entity_id=student.pk,
        before_json={"status": before},
        after_json={"status": new_status},
        headline=f"Enrollment status set to {new_status}",
        campus_id=student.campus_id,
    )


def rebuild_subject_summaries(
    classroom,
    subject,
    *,
    config=None,
    actor=None,
    memberships=None,
    apply_status=False,
):
    """Rebuild SubjectSummary rows for one classroom subject and return them."""
    config = config or _config()
    roster = list(_roster_qs(classroom))
    period_by_code = _period_map(classroom.academic_year_id)
    entries = list(
        GradeEntry.objects.filter(classroom=classroom, subject=subject).select_related(
            "marking_period", "student"
        )
    )
    if not entries and not SubjectSummary.objects.filter(
        classroom=classroom, subject=subject
    ).exists():
        return []

    by_student_period = {(row.student_id, row.marking_period_id): row for row in entries}
    has_any = bool(entries)
    summaries = []
    for student in roster:
        scores = _scores_for_student(by_student_period, student.pk, period_by_code)
        started = bool(scores)
        sem1 = (
            semester_average(
                scores,
                SEM1_CODES,
                config.marking_period_weight,
                config.semester_exam_weight,
            )
            if any(code in scores for code in SEM1_CODES)
            else None
        )
        sem2 = (
            semester_average(
                scores,
                SEM2_CODES,
                config.marking_period_weight,
                config.semester_exam_weight,
            )
            if any(code in scores for code in SEM2_CODES)
            else None
        )
        yearly = yearly_average(sem1, sem2)
        if not (started or has_any):
            continue
        if not started:
            summaries.append(
                {
                    "student": student,
                    "sem1_avg": None,
                    "sem2_avg": None,
                    "yearly_avg": None,
                    "rank_value": None,
                    "standing": None,
                }
            )
            continue
        standing_avg = yearly if yearly is not None else (sem1 if sem1 is not None else sem2)
        summaries.append(
            {
                "student": student,
                "sem1_avg": sem1,
                "sem2_avg": sem2,
                "yearly_avg": yearly,
                "rank_value": _rank_value(yearly, sem1, sem2),
                "standing": _standing_for(
                    standing_avg,
                    config.pass_threshold,
                    config.honor_roll_threshold,
                ),
            }
        )

    if not summaries and has_any:
        # Scores exist for students no longer on the roster; clear subject rows.
        SubjectSummary.objects.filter(classroom=classroom, subject=subject).delete()
        return []

    if not has_any:
        SubjectSummary.objects.filter(classroom=classroom, subject=subject).delete()
        return []

    scored_indices = [i for i, row in enumerate(summaries) if row["rank_value"] is not None]
    scored_ranks = (
        competition_ranks([summaries[i]["rank_value"] for i in scored_indices])
        if scored_indices
        else []
    )
    ranks = [None] * len(summaries)
    for pos, idx in enumerate(scored_indices):
        ranks[idx] = scored_ranks[pos]
    kept_ids = []
    result = []
    for index, row in enumerate(summaries):
        summary, _created = SubjectSummary.objects.update_or_create(
            student=row["student"],
            classroom=classroom,
            subject=subject,
            defaults={
                "sem1_avg": row["sem1_avg"],
                "sem2_avg": row["sem2_avg"],
                "yearly_avg": row["yearly_avg"],
                "rank": ranks[index],
                "standing": row["standing"],
            },
        )
        kept_ids.append(summary.pk)
        result.append(summary)
    SubjectSummary.objects.filter(classroom=classroom, subject=subject).exclude(
        pk__in=kept_ids
    ).delete()
    return result


def rebuild_term_summaries(
    classroom,
    *,
    config=None,
    actor=None,
    memberships=None,
):
    """Rebuild TermSummary for a classroom and sync enrollment status when yearly exists."""
    config = config or _config()
    roster = list(_roster_qs(classroom))
    subject_ids = list(
        ClassSubjectAssignment.objects.filter(classroom=classroom).values_list(
            "subject_id", flat=True
        )
    )
    subject_rows = list(
        SubjectSummary.objects.filter(
            classroom=classroom,
            subject_id__in=subject_ids,
            student__in=roster,
        )
    )
    by_student = {}
    for row in subject_rows:
        by_student.setdefault(row.student_id, []).append(row)

    payloads = []
    for student in roster:
        rows = by_student.get(student.pk, [])
        if not rows:
            continue
        sem1_values = [row.sem1_avg for row in rows if row.sem1_avg is not None]
        sem2_values = [row.sem2_avg for row in rows if row.sem2_avg is not None]
        yearly_values = [row.yearly_avg for row in rows if row.yearly_avg is not None]
        sem1 = (
            _quantize(sum(sem1_values) / Decimal(len(sem1_values)))
            if sem1_values
            else None
        )
        sem2 = (
            _quantize(sum(sem2_values) / Decimal(len(sem2_values)))
            if sem2_values
            else None
        )
        yearly = (
            _quantize(sum(yearly_values) / Decimal(len(yearly_values)))
            if yearly_values
            else None
        )
        standing = _standing_for(
            yearly,
            config.pass_threshold,
            config.honor_roll_threshold,
        )
        payloads.append(
            {
                "student": student,
                "sem1_avg": sem1,
                "sem2_avg": sem2,
                "yearly_avg": yearly,
                "standing": standing,
                "rank_value": yearly,
            }
        )

    ranked = [row for row in payloads if row["yearly_avg"] is not None]
    unranked = [row for row in payloads if row["yearly_avg"] is None]
    ranks = competition_ranks([row["rank_value"] for row in ranked]) if ranked else []
    kept_ids = []
    for index, row in enumerate(ranked):
        summary, _created = TermSummary.objects.update_or_create(
            student=row["student"],
            classroom=classroom,
            defaults={
                "sem1_avg": row["sem1_avg"],
                "sem2_avg": row["sem2_avg"],
                "yearly_avg": row["yearly_avg"],
                "rank": ranks[index],
                "standing": row["standing"],
            },
        )
        kept_ids.append(summary.pk)
        if actor is not None and memberships is not None:
            _apply_status(
                row["student"],
                row["standing"],
                actor=actor,
                memberships=memberships,
            )
    for row in unranked:
        summary, _created = TermSummary.objects.update_or_create(
            student=row["student"],
            classroom=classroom,
            defaults={
                "sem1_avg": row["sem1_avg"],
                "sem2_avg": row["sem2_avg"],
                "yearly_avg": None,
                "rank": None,
                "standing": None,
            },
        )
        kept_ids.append(summary.pk)
    TermSummary.objects.filter(classroom=classroom).exclude(pk__in=kept_ids).delete()


def rebuild_classroom(classroom, *, config=None, actor=None, memberships=None):
    config = config or _config()
    subjects = Subject.objects.filter(
        classroom_assignments__classroom=classroom
    ).distinct()
    scored_subjects = set(
        GradeEntry.objects.filter(classroom=classroom).values_list("subject_id", flat=True)
    )
    existing_subjects = set(
        SubjectSummary.objects.filter(classroom=classroom).values_list(
            "subject_id", flat=True
        )
    )
    for subject in subjects:
        if subject.pk in scored_subjects or subject.pk in existing_subjects:
            rebuild_subject_summaries(
                classroom,
                subject,
                config=config,
                actor=actor,
                memberships=memberships,
            )
    rebuild_term_summaries(
        classroom,
        config=config,
        actor=actor,
        memberships=memberships,
    )


def rebuild_current_year(*, actor=None, memberships=None):
    config = _config()
    if config.academic_year_id is None:
        return
    classrooms = Classroom.objects.filter(academic_year_id=config.academic_year_id)
    for classroom in classrooms:
        rebuild_classroom(
            classroom,
            config=config,
            actor=actor,
            memberships=memberships or [],
        )


def _parse_score(raw):
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        _invalid("score", "Enter a numeric score between 0 and 100.")
    if value != value.quantize(TWOPLACES):
        _invalid("score", "Use at most two decimal places.")
    if value < ZERO or value > HUNDRED:
        _invalid("score", "Score must be between 0 and 100.")
    return value


def get_sheet(query_params, memberships, actor=None):
    roles = _roles(memberships)
    if not roles.intersection(READ_ROLES):
        raise PermissionDenied()

    classroom_id = _parse_uuid(query_params.get("classroom_id"), "classroom_id")
    subject_id = _parse_uuid(query_params.get("subject_id"), "subject_id")
    period_id = _parse_uuid(query_params.get("marking_period_id"), "marking_period_id")

    classroom = (
        Classroom.objects.select_related("campus", "academic_year", "homeroom_teacher")
        .filter(pk=classroom_id)
        .first()
    )
    if classroom is None:
        _invalid("classroom_id", "Classroom was not found.")
    subject = Subject.objects.filter(pk=subject_id).first()
    if subject is None:
        _invalid("subject_id", "Subject was not found.")
    if not ClassSubjectAssignment.objects.filter(
        classroom=classroom, subject=subject
    ).exists():
        _invalid("subject_id", "Subject is not assigned to this classroom.")
    period = MarkingPeriod.objects.filter(pk=period_id).first()
    if period is None:
        _invalid("marking_period_id", "Marking period was not found.")
    if period.academic_year_id != classroom.academic_year_id:
        _invalid("marking_period_id", "Marking period must belong to this classroom's year.")

    _assert_read_subject(classroom, subject, memberships)

    config = _config()
    roster = list(_roster_qs(classroom))
    if PARENT in roles and not roles.intersection(
        {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS, TEACHER}
    ):
        visible = _linked_student_ids(memberships)
        roster = [row for row in roster if row.pk in visible]
    elif STUDENT in roles and not roles.intersection(
        {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS, TEACHER}
    ):
        visible = _own_student_ids(memberships)
        roster = [row for row in roster if row.pk in visible]

    period_by_code = _period_map(classroom.academic_year_id)
    entries = list(
        GradeEntry.objects.filter(classroom=classroom, subject=subject).select_related(
            "marking_period"
        )
    )
    by_student_period = {(row.student_id, row.marking_period_id): row for row in entries}
    subject_summaries = {
        row.student_id: row
        for row in SubjectSummary.objects.filter(classroom=classroom, subject=subject)
    }
    term_summaries = {
        row.student_id: row
        for row in TermSummary.objects.filter(classroom=classroom)
    }

    rows = []
    for student in roster:
        scores = {}
        remark = ""
        for code in PERIOD_CODES:
            marking = period_by_code.get(code)
            if marking is None:
                scores[code] = None
                continue
            entry = by_student_period.get((student.pk, marking.pk))
            scores[code] = None if entry is None else _money(entry.score)
            if marking.pk == period.pk and entry is not None:
                remark = entry.teacher_remark
        subject_summary = subject_summaries.get(student.pk)
        term_summary = term_summaries.get(student.pk)
        rows.append(
            {
                "student_id": str(student.pk),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "scores": {
                    "P1": scores.get("P1"),
                    "P2": scores.get("P2"),
                    "P3": scores.get("P3"),
                    "SEM1_EXAM": scores.get("SEM1_EXAM"),
                    "P4": scores.get("P4"),
                    "P5": scores.get("P5"),
                    "P6": scores.get("P6"),
                    "SEM2_EXAM": scores.get("SEM2_EXAM"),
                },
                "teacher_remark": remark,
                "subject_sem1_avg": _money(
                    None if subject_summary is None else subject_summary.sem1_avg
                ),
                "subject_sem2_avg": _money(
                    None if subject_summary is None else subject_summary.sem2_avg
                ),
                "subject_yearly_avg": _money(
                    None if subject_summary is None else subject_summary.yearly_avg
                ),
                "subject_rank": None if subject_summary is None else subject_summary.rank,
                "subject_standing": (
                    None
                    if subject_summary is None or subject_summary.standing is None
                    else STANDING_LABEL.get(
                        subject_summary.standing, subject_summary.standing
                    )
                ),
                "overall_sem1_avg": _money(
                    None if term_summary is None else term_summary.sem1_avg
                ),
                "overall_sem2_avg": _money(
                    None if term_summary is None else term_summary.sem2_avg
                ),
                "overall_yearly_avg": _money(
                    None if term_summary is None else term_summary.yearly_avg
                ),
                "class_rank": None if term_summary is None else term_summary.rank,
                "class_standing": (
                    None
                    if term_summary is None or term_summary.standing is None
                    else STANDING_LABEL.get(term_summary.standing, term_summary.standing)
                ),
            }
        )

    return {
        "classroom_id": str(classroom.pk),
        "classroom_name": classroom.display_name,
        "subject_id": str(subject.pk),
        "subject_name": subject.name,
        "marking_period": {
            "id": str(period.pk),
            "code": period.code,
            "label": PERIOD_COLUMN_LABEL.get(period.code, period.code),
            "is_locked": period.is_locked,
        },
        "pass_threshold": _money(config.pass_threshold),
        "honor_roll_threshold": _money(config.honor_roll_threshold),
        "marking_period_weight": _money(config.marking_period_weight),
        "semester_exam_weight": _money(config.semester_exam_weight),
        "can_write": _can_write_subject(classroom, subject, memberships),
        "can_lock": _can_lock(memberships),
        "rows": rows,
    }


def _can_read_matrix(classroom, memberships):
    roles = _roles(memberships)
    if roles.intersection({PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS}):
        return True
    if PARENT in roles or STUDENT in roles:
        return True
    if TEACHER in roles:
        return classroom.homeroom_teacher_id in _teacher_user_ids(memberships)
    return False


def get_matrix(query_params, memberships, actor=None):
    roles = _roles(memberships)
    if not roles.intersection(READ_ROLES):
        raise PermissionDenied()

    classroom_id = _parse_uuid(query_params.get("classroom_id"), "classroom_id")
    classroom = (
        Classroom.objects.select_related("campus", "academic_year", "homeroom_teacher")
        .filter(pk=classroom_id)
        .first()
    )
    if classroom is None:
        _invalid("classroom_id", "Classroom was not found.")
    if not _can_read_matrix(classroom, memberships):
        raise PermissionDenied()

    config = _config()
    roster = list(_roster_qs(classroom))
    if PARENT in roles and not roles.intersection(
        {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS, TEACHER}
    ):
        visible = _linked_student_ids(memberships)
        roster = [row for row in roster if row.pk in visible]
    elif STUDENT in roles and not roles.intersection(
        {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS, TEACHER}
    ):
        visible = _own_student_ids(memberships)
        roster = [row for row in roster if row.pk in visible]

    assignments = list(
        ClassSubjectAssignment.objects.filter(classroom=classroom)
        .select_related("subject")
        .order_by("subject__sort_order", "subject__name")
    )
    subject_summaries = {
        (row.student_id, row.subject_id): row
        for row in SubjectSummary.objects.filter(classroom=classroom)
    }
    term_summaries = {
        row.student_id: row
        for row in TermSummary.objects.filter(classroom=classroom)
    }

    rows = []
    for student in roster:
        subject_cells = {}
        for assignment in assignments:
            sub = assignment.subject
            summary = subject_summaries.get((student.pk, sub.pk))
            if summary is None:
                subject_cells[str(sub.pk)] = {
                    "sem1_avg": None,
                    "sem2_avg": None,
                    "yearly_avg": None,
                    "weighted_avg": None,
                    "rank": None,
                    "standing": None,
                }
            else:
                weighted = (
                    summary.yearly_avg
                    if summary.yearly_avg is not None
                    else (summary.sem1_avg if summary.sem1_avg is not None else summary.sem2_avg)
                )
                subject_cells[str(sub.pk)] = {
                    "sem1_avg": _money(summary.sem1_avg),
                    "sem2_avg": _money(summary.sem2_avg),
                    "yearly_avg": _money(summary.yearly_avg),
                    "weighted_avg": _money(weighted),
                    "rank": summary.rank,
                    "standing": (
                        None
                        if summary.standing is None
                        else STANDING_LABEL.get(summary.standing, summary.standing)
                    ),
                }
        term = term_summaries.get(student.pk)
        rows.append(
            {
                "student_id": str(student.pk),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "subjects": subject_cells,
                "overall_sem1_avg": _money(None if term is None else term.sem1_avg),
                "overall_sem2_avg": _money(None if term is None else term.sem2_avg),
                "overall_yearly_avg": _money(None if term is None else term.yearly_avg),
                "class_rank": None if term is None else term.rank,
                "class_standing": (
                    None
                    if term is None or term.standing is None
                    else STANDING_LABEL.get(term.standing, term.standing)
                ),
            }
        )

    return {
        "classroom_id": str(classroom.pk),
        "classroom_name": classroom.display_name,
        "academic_year_id": str(classroom.academic_year_id),
        "academic_year_label": classroom.academic_year.label,
        "pass_threshold": _money(config.pass_threshold),
        "honor_roll_threshold": _money(config.honor_roll_threshold),
        "marking_period_weight": _money(config.marking_period_weight),
        "semester_exam_weight": _money(config.semester_exam_weight),
        "subjects": [
            {
                "id": str(a.subject_id),
                "code": a.subject.code,
                "name": a.subject.name,
            }
            for a in assignments
        ],
        "rows": rows,
    }


@transaction.atomic
def save_sheet(payload, memberships, actor, *, unmatched_since=None):
    roles = _roles(memberships)
    if not roles.intersection(WRITE_ROLES):
        raise PermissionDenied()

    parsed_unmatched = None
    if unmatched_since:
        parsed_unmatched = parse_timestamp(str(unmatched_since).strip())
        if parsed_unmatched is None:
            raise EnvelopeError(
                400,
                "validation_error",
                "If-Unmatched-Since is not a valid time.",
            )

    classroom_id = _parse_uuid(payload.get("classroom_id"), "classroom_id")
    subject_id = _parse_uuid(payload.get("subject_id"), "subject_id")
    period_id = _parse_uuid(payload.get("marking_period_id"), "marking_period_id")

    classroom = (
        Classroom.objects.select_for_update()
        .select_related("campus", "academic_year")
        .filter(pk=classroom_id)
        .first()
    )
    if classroom is None:
        _invalid("classroom_id", "Classroom was not found.")
    subject = Subject.objects.filter(pk=subject_id).first()
    if subject is None:
        _invalid("subject_id", "Subject was not found.")
    if not ClassSubjectAssignment.objects.filter(
        classroom=classroom, subject=subject
    ).exists():
        _invalid("subject_id", "Subject is not assigned to this classroom.")
    period = MarkingPeriod.objects.select_for_update().filter(pk=period_id).first()
    if period is None:
        _invalid("marking_period_id", "Marking period was not found.")
    if period.academic_year_id != classroom.academic_year_id:
        _invalid("marking_period_id", "Marking period must belong to this classroom's year.")

    _assert_write_subject(classroom, subject, memberships)

    if period.is_locked:
        raise EnvelopeError(
            403,
            "period_locked",
            "This marking period is locked. Unlock it before saving scores.",
            server_record={"marking_period_id": str(period.pk)},
        )

    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list):
        _invalid("entries", "Include a list of score entries.")

    roster = {student.pk: student for student in _roster_qs(classroom)}
    seen = set()
    updates = []
    for item in raw_entries:
        if not isinstance(item, dict):
            _invalid("entries", "Each entry must be an object.")
        student_id = _parse_uuid(item.get("student_id"), "student_id")
        if student_id not in roster:
            _invalid("student_id", "Student is not on this classroom roster.")
        if student_id in seen:
            _invalid("student_id", "Duplicate student in the grade sheet.")
        seen.add(student_id)
        score = _parse_score(item.get("score"))
        remark = str(item.get("teacher_remark") or "").strip()[:300]
        updates.append((roster[student_id], score, remark))

    existing = {
        row.student_id: row
        for row in GradeEntry.objects.select_for_update().filter(
            classroom=classroom,
            subject=subject,
            marking_period=period,
            student_id__in=seen,
        )
    }
    if parsed_unmatched is not None:
        conflict = any(row.updated_at > parsed_unmatched for row in existing.values())
        if conflict:
            raise EnvelopeError(
                409,
                "SYNC_CONFLICT",
                "The record changed since you last read it.",
                server_record=get_sheet(
                    {
                        "classroom_id": str(classroom.pk),
                        "subject_id": str(subject.pk),
                        "marking_period_id": str(period.pk),
                    },
                    memberships,
                    actor=actor,
                ),
            )

    for student, score, remark in updates:
        previous = existing.get(student.pk)
        if score is None:
            if previous is not None:
                before = {
                    "score": _money(previous.score),
                    "teacher_remark": previous.teacher_remark,
                }
                entry_id = previous.pk
                previous.delete()
                _audit(
                    actor=actor,
                    memberships=memberships,
                    action="grade_delete",
                    entity_type="GradeEntry",
                    entity_id=entry_id,
                    before_json=before,
                    after_json={"score": None, "teacher_remark": ""},
                    headline=f"Cleared {subject.name} {PERIOD_COLUMN_LABEL.get(period.code, period.code)} for {student.full_name}",
                    campus_id=classroom.campus_id,
                )
            continue

        before = None if previous is None else {
            "score": _money(previous.score),
            "teacher_remark": previous.teacher_remark,
        }
        if previous is None:
            entry = GradeEntry.objects.create(
                student=student,
                classroom=classroom,
                subject=subject,
                marking_period=period,
                score=score,
                teacher_remark=remark,
            )
            changed = True
        else:
            changed = previous.score != score or previous.teacher_remark != remark
            previous.score = score
            previous.teacher_remark = remark
            previous.save(update_fields=["score", "teacher_remark", "updated_at"])
            entry = previous
        if changed:
            _audit(
                actor=actor,
                memberships=memberships,
                action="grade_update",
                entity_type="GradeEntry",
                entity_id=entry.pk,
                before_json=before,
                after_json={"score": _money(score), "teacher_remark": remark},
                headline=f"Updated {subject.name} {PERIOD_COLUMN_LABEL.get(period.code, period.code)} for {student.full_name}",
                campus_id=classroom.campus_id,
            )

    config = _config()
    rebuild_subject_summaries(
        classroom,
        subject,
        config=config,
        actor=actor,
        memberships=memberships,
    )
    rebuild_term_summaries(
        classroom,
        config=config,
        actor=actor,
        memberships=memberships,
    )
    return get_sheet(
        {
            "classroom_id": str(classroom.pk),
            "subject_id": str(subject.pk),
            "marking_period_id": str(period.pk),
        },
        memberships,
        actor=actor,
    )


@transaction.atomic
def set_period_lock(period_id, memberships, actor, *, locked):
    _assert_lock(memberships)
    period = MarkingPeriod.objects.select_for_update().filter(pk=period_id).first()
    if period is None:
        raise NotFound()
    if period.is_locked == locked:
        return {
            "id": str(period.pk),
            "code": period.code,
            "label": PERIOD_COLUMN_LABEL.get(period.code, period.code),
            "is_locked": period.is_locked,
        }
    before = {"is_locked": period.is_locked}
    period.is_locked = locked
    period.save(update_fields=["is_locked", "updated_at"])
    action = "period_lock" if locked else "period_unlock"
    _audit(
        actor=actor,
        memberships=memberships,
        action=action,
        entity_type="MarkingPeriod",
        entity_id=period.pk,
        before_json=before,
        after_json={"is_locked": period.is_locked},
        headline=(
            f"Locked {PERIOD_COLUMN_LABEL.get(period.code, period.code)}"
            if locked
            else f"Unlocked {PERIOD_COLUMN_LABEL.get(period.code, period.code)}"
        ),
    )
    return {
        "id": str(period.pk),
        "code": period.code,
        "label": PERIOD_COLUMN_LABEL.get(period.code, period.code),
        "is_locked": period.is_locked,
    }


@transaction.atomic
def set_semester_lock(semester, memberships, actor, *, locked):
    _assert_lock(memberships)
    if semester not in (1, 2):
        _invalid("semester", "Semester must be 1 or 2.")
    config = _config()
    if config.academic_year_id is None:
        raise NotFound()
    periods = list(
        MarkingPeriod.objects.select_for_update()
        .filter(academic_year_id=config.academic_year_id, semester=semester)
        .order_by("code")
    )
    if not periods:
        raise NotFound()
    updated = []
    for period in periods:
        if period.is_locked != locked:
            before = {"is_locked": period.is_locked}
            period.is_locked = locked
            period.save(update_fields=["is_locked", "updated_at"])
            _audit(
                actor=actor,
                memberships=memberships,
                action="period_lock" if locked else "period_unlock",
                entity_type="MarkingPeriod",
                entity_id=period.pk,
                before_json=before,
                after_json={"is_locked": period.is_locked},
                headline=(
                    f"Locked {PERIOD_COLUMN_LABEL.get(period.code, period.code)}"
                    if locked
                    else f"Unlocked {PERIOD_COLUMN_LABEL.get(period.code, period.code)}"
                ),
            )
        updated.append(
            {
                "id": str(period.pk),
                "code": period.code,
                "label": PERIOD_COLUMN_LABEL.get(period.code, period.code),
                "is_locked": period.is_locked,
            }
        )
    return {"semester": semester, "is_locked": locked, "periods": updated}


def on_student_classroom_change(student, old_classroom, new_classroom, *, actor=None, memberships=None):
    """Move same-year scores with the student; drop subjects the new class does not teach."""
    memberships = memberships or []
    if old_classroom is None and new_classroom is None:
        return
    if (
        old_classroom is not None
        and new_classroom is not None
        and old_classroom.academic_year_id != new_classroom.academic_year_id
    ):
        # Other year: leave old scores alone; new year starts blank.
        if old_classroom is not None:
            rebuild_classroom(old_classroom, actor=actor, memberships=memberships)
        return

    if old_classroom is not None and new_classroom is None:
        # Withdraw path: keep scores, leave ranks.
        rebuild_classroom(old_classroom, actor=actor, memberships=memberships)
        return

    if old_classroom is None and new_classroom is not None:
        rebuild_classroom(new_classroom, actor=actor, memberships=memberships)
        return

    # Same-year move.
    new_subject_ids = set(
        ClassSubjectAssignment.objects.filter(classroom=new_classroom).values_list(
            "subject_id", flat=True
        )
    )
    entries = list(GradeEntry.objects.filter(student=student, classroom=old_classroom))
    for entry in entries:
        if entry.subject_id not in new_subject_ids:
            _audit(
                actor=actor,
                memberships=memberships,
                action="grade_delete",
                entity_type="GradeEntry",
                entity_id=entry.pk,
                before_json={
                    "score": _money(entry.score),
                    "subject_id": str(entry.subject_id),
                    "marking_period_id": str(entry.marking_period_id),
                },
                after_json=None,
                headline=f"Deleted {entry.subject.name} score for {student.full_name} after classroom move",
                campus_id=old_classroom.campus_id,
            )
            entry.delete()
        else:
            entry.classroom = new_classroom
            entry.save(update_fields=["classroom", "updated_at"])
    SubjectSummary.objects.filter(student=student, classroom=old_classroom).delete()
    TermSummary.objects.filter(student=student, classroom=old_classroom).delete()
    rebuild_classroom(old_classroom, actor=actor, memberships=memberships)
    rebuild_classroom(new_classroom, actor=actor, memberships=memberships)


def on_student_withdrawn(student, old_classroom, *, actor=None, memberships=None):
    if old_classroom is None:
        return
    rebuild_classroom(old_classroom, actor=actor, memberships=memberships or [])


def on_subjects_replaced(classroom, removed_subject_ids, *, actor=None, memberships=None):
    if not removed_subject_ids:
        return
    memberships = memberships or []
    for subject_id in removed_subject_ids:
        for entry in GradeEntry.objects.filter(
            classroom=classroom, subject_id=subject_id
        ).select_related("subject", "student"):
            _audit(
                actor=actor,
                memberships=memberships,
                action="grade_delete",
                entity_type="GradeEntry",
                entity_id=entry.pk,
                before_json={
                    "score": _money(entry.score),
                    "subject_id": str(entry.subject_id),
                },
                after_json=None,
                headline=f"Deleted {entry.subject.name} scores after subject removal",
                campus_id=classroom.campus_id,
            )
        GradeEntry.objects.filter(classroom=classroom, subject_id=subject_id).delete()
        SubjectSummary.objects.filter(
            classroom=classroom, subject_id=subject_id
        ).delete()
    rebuild_classroom(classroom, actor=actor, memberships=memberships)


def on_grading_settings_changed(*, actor=None, memberships=None):
    rebuild_current_year(actor=actor, memberships=memberships or [])
