"""Year-end student promotion engine, overrides, and academic year structure cloning."""

import csv
import io
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import PRINCIPAL, REGISTRAR, VP_INSTRUCTION
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    ClassSubjectAssignment,
    Classroom,
    GradeLevel,
    PromotionDecision,
    SchoolConfig,
    Student,
    SubjectSummary,
    TermSummary,
)

PROMOTION_ROLES = frozenset({PRINCIPAL, REGISTRAR, VP_INSTRUCTION})
CORE_SUBJECT_CODES = ("mathematics", "english-language")
TWOPLACES = Decimal("0.01")
HUNDRED = Decimal("100.00")
ZERO = Decimal("0.00")
PROBATION_MARGIN = Decimal("5.00")
ROSTER_STATUSES = frozenset(
    {
        Student.Status.ACTIVE,
        Student.Status.HONOR_ROLL,
        Student.Status.AT_RISK,
    }
)
OUTCOME_LABELS = dict(PromotionDecision.Outcome.choices)


def _roles(memberships):
    return {row.role for row in memberships}


def _primary_role(memberships):
    for row in memberships:
        if row.role in PROMOTION_ROLES:
            return row.role
    return memberships[0].role if memberships else ""


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _quantize(value):
    return Decimal(value).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _parse_threshold(raw, default=Decimal("70.00")):
    if raw in (None, ""):
        return _quantize(default)
    try:
        parsed = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        _invalid("pass_threshold", "Enter a valid pass threshold percentage.")
    if parsed < ZERO or parsed > HUNDRED:
        _invalid("pass_threshold", "Pass threshold must be between 0 and 100.")
    return _quantize(parsed)


def _default_pass_threshold():
    config = SchoolConfig.objects.first()
    if config is not None and config.pass_threshold is not None:
        return _quantize(config.pass_threshold)
    return Decimal("70.00")


def _grade_order_maps():
    ordered = list(GradeLevel.objects.order_by("sort_order", "name"))
    by_id = {grade.pk: grade for grade in ordered}
    next_by_id = {}
    for idx, grade in enumerate(ordered):
        next_by_id[grade.pk] = ordered[idx + 1] if idx + 1 < len(ordered) else None
    return by_id, next_by_id


def _pick_target_classroom(from_classroom, target_grade, classrooms_by_key):
    if from_classroom is None or target_grade is None:
        return None
    candidates = classrooms_by_key.get((from_classroom.campus_id, target_grade.pk), [])
    if not candidates:
        return None
    for room in candidates:
        if (
            room.section_name == from_classroom.section_name
            and room.department_id == from_classroom.department_id
        ):
            return room
    for room in candidates:
        if room.section_name == from_classroom.section_name:
            return room
    if from_classroom.department_id is not None:
        for room in candidates:
            if room.department_id == from_classroom.department_id:
                return room
    return candidates[0]


def _classify_student(grade_name, yearly_avg, core_results, pass_threshold):
    probation_floor = max(ZERO, pass_threshold - PROBATION_MARGIN)
    failed_core = [
        name for _code, name, avg in core_results if avg is None or avg < pass_threshold
    ]

    if grade_name == "Grade 12":
        if yearly_avg is not None and yearly_avg >= pass_threshold and not failed_core:
            return (
                PromotionDecision.Outcome.GRADUATED,
                failed_core,
                f"Yearly average {yearly_avg:.2f}% meets >= {pass_threshold:.2f}% and core subjects passed.",
            )
        if yearly_avg is None:
            return (
                PromotionDecision.Outcome.RETAINED,
                failed_core,
                "Grade 12 yearly average is incomplete or not yet recorded.",
            )
        if yearly_avg >= pass_threshold and failed_core:
            return (
                PromotionDecision.Outcome.RETAINED,
                failed_core,
                f"Yearly average {yearly_avg:.2f}% meets threshold, but failed core subject(s): {', '.join(failed_core)}.",
            )
        return (
            PromotionDecision.Outcome.RETAINED,
            failed_core,
            f"Grade 12 yearly average {yearly_avg:.2f}% is below {pass_threshold:.2f}%.",
        )

    if yearly_avg is None:
        return (
            PromotionDecision.Outcome.RETAINED,
            failed_core,
            "Yearly average is incomplete or not yet recorded.",
        )
    if yearly_avg >= pass_threshold and not failed_core:
        return (
            PromotionDecision.Outcome.PROMOTED,
            failed_core,
            f"Yearly average {yearly_avg:.2f}% meets >= {pass_threshold:.2f}% and core subjects passed.",
        )
    if yearly_avg >= pass_threshold and failed_core:
        return (
            PromotionDecision.Outcome.PROBATION,
            failed_core,
            f"Yearly average {yearly_avg:.2f}% meets threshold, but failed core subject(s): {', '.join(failed_core)}.",
        )
    if yearly_avg >= probation_floor:
        return (
            PromotionDecision.Outcome.PROBATION,
            failed_core,
            f"Borderline yearly average {yearly_avg:.2f}% ({probation_floor:.2f}%–{pass_threshold:.2f}%).",
        )
    return (
        PromotionDecision.Outcome.RETAINED,
        failed_core,
        f"Yearly average {yearly_avg:.2f}% is below {probation_floor:.2f}%.",
    )


def _classroom_option_payload(room):
    return {
        "id": str(room.pk),
        "name": room.display_name,
        "campus_id": str(room.campus_id),
        "campus_name": room.campus.name,
        "grade_level_id": str(room.grade_level_id),
        "grade_level_name": room.grade_level.name,
        "grade_sort_order": room.grade_level.sort_order,
        "section_name": room.section_name,
        "department_name": room.department.name if room.department else "",
    }


def clone_academic_year_structure(
    target_year_id,
    *,
    source_year_id=None,
    actor=None,
    memberships=None,
):
    """Idempotently copy classrooms and subject assignments from a prior academic year."""
    target_year = AcademicYear.objects.filter(pk=target_year_id).first()
    if target_year is None:
        raise NotFound("Target academic year not found.")

    if source_year_id not in (None, ""):
        parsed_source = _parse_uuid(source_year_id, "source_academic_year_id")
        if parsed_source == target_year.pk:
            _invalid(
                "source_academic_year_id",
                "Source academic year must differ from the target academic year.",
            )
        source_year = AcademicYear.objects.filter(pk=parsed_source).first()
        if source_year is None:
            raise NotFound("Source academic year not found.")
    else:
        source_year = (
            AcademicYear.objects.exclude(pk=target_year.pk)
            .filter(classrooms__isnull=False)
            .distinct()
            .order_by("-label")
            .first()
        )
        if source_year is None:
            _invalid(
                "source_academic_year_id",
                "No prior academic year with classrooms was found to clone from.",
            )

    source_classrooms = list(
        Classroom.objects.filter(academic_year=source_year)
        .select_related("campus", "grade_level", "department", "homeroom_teacher")
        .prefetch_related("subject_assignments__subject", "subject_assignments__teacher")
        .order_by("campus__name", "grade_level__sort_order", "section_name")
    )

    classrooms_created = 0
    classrooms_existing = 0
    assignments_created = 0
    assignments_existing = 0

    with transaction.atomic():
        for src in source_classrooms:
            dest, was_created = Classroom.objects.get_or_create(
                campus=src.campus,
                academic_year=target_year,
                grade_level=src.grade_level,
                section_name=src.section_name,
                department=src.department,
                defaults={
                    "session": src.session,
                    "homeroom_teacher": src.homeroom_teacher,
                    "capacity": src.capacity,
                    "room_label": src.room_label,
                },
            )
            if was_created:
                classrooms_created += 1
            else:
                classrooms_existing += 1

            for asgn in src.subject_assignments.all():
                _row, asgn_created = ClassSubjectAssignment.objects.get_or_create(
                    classroom=dest,
                    subject=asgn.subject,
                    defaults={"teacher": asgn.teacher},
                )
                if asgn_created:
                    assignments_created += 1
                else:
                    assignments_existing += 1

        write_audit_event(
            actor=actor,
            role=_primary_role(memberships or []),
            app_scope="demo",
            module="promotions",
            entity_type="academic_year",
            entity_id=target_year.pk,
            action="academic_year_clone_structure",
            after_json={
                "source_academic_year_id": str(source_year.pk),
                "source_academic_year_label": source_year.label,
                "target_academic_year_id": str(target_year.pk),
                "target_academic_year_label": target_year.label,
                "classrooms_created": classrooms_created,
                "classrooms_existing": classrooms_existing,
                "assignments_created": assignments_created,
                "assignments_existing": assignments_existing,
            },
            headline=f"Cloned {classrooms_created} classrooms from {source_year.label} to {target_year.label}",
        )

    return {
        "source_academic_year_id": str(source_year.pk),
        "source_academic_year_label": source_year.label,
        "target_academic_year_id": str(target_year.pk),
        "target_academic_year_label": target_year.label,
        "classrooms_created": classrooms_created,
        "classrooms_existing": classrooms_existing,
        "assignments_created": assignments_created,
        "assignments_existing": assignments_existing,
        "total_target_classrooms": Classroom.objects.filter(academic_year=target_year).count(),
    }


def preview_promotions(query_params, memberships):
    """Evaluate active students in from_year against Liberian promotion rules."""
    if not (_roles(memberships) & PROMOTION_ROLES):
        raise PermissionDenied("You do not have permission to preview promotions.")

    from_year_id = _parse_uuid(query_params.get("from_year"), "from_year")
    to_year_id = _parse_uuid(query_params.get("to_year"), "to_year")
    if from_year_id == to_year_id:
        _invalid("to_year", "Target academic year must differ from source academic year.")

    from_year = AcademicYear.objects.filter(pk=from_year_id).first()
    if from_year is None:
        raise NotFound("Source academic year not found.")
    to_year = AcademicYear.objects.filter(pk=to_year_id).first()
    if to_year is None:
        raise NotFound("Target academic year not found.")

    pass_threshold = _parse_threshold(
        query_params.get("pass_threshold"),
        default=_default_pass_threshold(),
    )
    probation_floor = max(ZERO, pass_threshold - PROBATION_MARGIN)

    campus_id = (
        _parse_uuid(query_params.get("campus_id"), "campus_id")
        if query_params.get("campus_id")
        else None
    )
    grade_level_id = (
        _parse_uuid(query_params.get("grade_level_id"), "grade_level_id")
        if query_params.get("grade_level_id")
        else None
    )

    _grades_by_id, next_grade_by_id = _grade_order_maps()

    target_classrooms = list(
        Classroom.objects.filter(academic_year=to_year)
        .select_related("campus", "grade_level", "department")
        .order_by(
            "campus__name",
            "grade_level__sort_order",
            "department__sort_order",
            "section_name",
        )
    )
    classrooms_by_key = {}
    for room in target_classrooms:
        classrooms_by_key.setdefault((room.campus_id, room.grade_level_id), []).append(room)

    students_qs = Student.objects.filter(
        current_classroom__academic_year=from_year,
        status__in=ROSTER_STATUSES,
    ).select_related(
        "campus",
        "current_classroom",
        "current_classroom__grade_level",
        "current_classroom__department",
    )
    if campus_id is not None:
        students_qs = students_qs.filter(campus_id=campus_id)
    if grade_level_id is not None:
        students_qs = students_qs.filter(current_classroom__grade_level_id=grade_level_id)
    pending_students = list(students_qs.order_by("student_code"))

    existing_decisions_qs = PromotionDecision.objects.filter(
        from_academic_year=from_year
    ).select_related(
        "student",
        "student__campus",
        "from_classroom",
        "from_classroom__grade_level",
        "from_classroom__department",
        "to_classroom",
        "to_classroom__grade_level",
        "to_classroom__department",
    )
    if campus_id is not None:
        existing_decisions_qs = existing_decisions_qs.filter(student__campus_id=campus_id)
    if grade_level_id is not None:
        existing_decisions_qs = existing_decisions_qs.filter(
            from_classroom__grade_level_id=grade_level_id
        )
    existing_by_student = {
        row.student_id: row for row in existing_decisions_qs.order_by("student__student_code")
    }

    classroom_ids = {s.current_classroom_id for s in pending_students if s.current_classroom_id}
    student_ids = [s.pk for s in pending_students]

    term_summaries = {
        (row.student_id, row.classroom_id): row
        for row in TermSummary.objects.filter(
            student_id__in=student_ids,
            classroom_id__in=classroom_ids,
        )
    }

    core_assignments_by_classroom = {}
    for asgn in ClassSubjectAssignment.objects.filter(
        classroom_id__in=classroom_ids,
        subject__code__in=CORE_SUBJECT_CODES,
    ).select_related("subject"):
        core_assignments_by_classroom.setdefault(asgn.classroom_id, []).append(asgn.subject)

    core_summaries = {
        (row.student_id, row.classroom_id, row.subject_id): row
        for row in SubjectSummary.objects.filter(
            student_id__in=student_ids,
            classroom_id__in=classroom_ids,
            subject__code__in=CORE_SUBJECT_CODES,
        )
    }

    rows = []
    counts = {
        "total": 0,
        "pending": 0,
        "already_decided": 0,
        "promoted": 0,
        "probation": 0,
        "retained": 0,
        "graduated": 0,
    }

    for student in pending_students:
        if student.pk in existing_by_student:
            continue
        classroom = student.current_classroom
        grade = classroom.grade_level if classroom else None
        term = term_summaries.get((student.pk, classroom.pk)) if classroom else None
        yearly_avg = _quantize(term.yearly_avg) if term and term.yearly_avg is not None else None

        core_subjects = core_assignments_by_classroom.get(classroom.pk, []) if classroom else []
        core_results = []
        for subject in core_subjects:
            subj_summary = core_summaries.get((student.pk, classroom.pk, subject.pk))
            subj_avg = (
                _quantize(subj_summary.yearly_avg)
                if subj_summary and subj_summary.yearly_avg is not None
                else None
            )
            core_results.append((subject.code, subject.name, subj_avg))

        recommended, failed_core, reason = _classify_student(
            grade.name if grade else "",
            yearly_avg,
            core_results,
            pass_threshold,
        )

        if recommended == PromotionDecision.Outcome.GRADUATED:
            default_room = None
        elif recommended == PromotionDecision.Outcome.RETAINED:
            default_room = _pick_target_classroom(classroom, grade, classrooms_by_key)
        else:
            next_grade = next_grade_by_id.get(grade.pk) if grade else None
            default_room = _pick_target_classroom(classroom, next_grade, classrooms_by_key)

        counts["total"] += 1
        counts["pending"] += 1
        counts[recommended] += 1

        rows.append(
            {
                "student_id": str(student.pk),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "campus_id": str(student.campus_id),
                "campus_name": student.campus.name,
                "from_classroom_id": str(classroom.pk) if classroom else None,
                "from_classroom_name": classroom.display_name if classroom else "",
                "from_grade_level_id": str(grade.pk) if grade else None,
                "from_grade_level_name": grade.name if grade else "",
                "from_grade_sort_order": grade.sort_order if grade else 0,
                "is_grade_12": bool(grade and grade.name == "Grade 12"),
                "yearly_avg": float(yearly_avg) if yearly_avg is not None else None,
                "failed_core_subjects": failed_core,
                "evaluation_reason": reason,
                "recommended_outcome": recommended,
                "recommended_label": OUTCOME_LABELS[recommended],
                "default_to_classroom_id": str(default_room.pk) if default_room else None,
                "default_to_classroom_name": default_room.display_name if default_room else None,
                "already_decided": False,
                "final_outcome": recommended,
                "override_reason": "",
            }
        )

    for decision in existing_by_student.values():
        student = decision.student
        from_room = decision.from_classroom
        from_grade = from_room.grade_level if from_room else None
        counts["total"] += 1
        counts["already_decided"] += 1
        counts[decision.final_outcome] += 1
        rows.append(
            {
                "student_id": str(student.pk),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "campus_id": str(student.campus_id),
                "campus_name": student.campus.name,
                "from_classroom_id": str(from_room.pk) if from_room else None,
                "from_classroom_name": from_room.display_name if from_room else "",
                "from_grade_level_id": str(from_grade.pk) if from_grade else None,
                "from_grade_level_name": from_grade.name if from_grade else "",
                "from_grade_sort_order": from_grade.sort_order if from_grade else 0,
                "is_grade_12": bool(from_grade and from_grade.name == "Grade 12"),
                "yearly_avg": float(decision.yearly_avg) if decision.yearly_avg is not None else None,
                "failed_core_subjects": [],
                "evaluation_reason": "Already processed for this academic year.",
                "recommended_outcome": decision.recommended_outcome,
                "recommended_label": OUTCOME_LABELS.get(
                    decision.recommended_outcome, decision.recommended_outcome
                ),
                "default_to_classroom_id": (
                    str(decision.to_classroom_id) if decision.to_classroom_id else None
                ),
                "default_to_classroom_name": (
                    decision.to_classroom.display_name if decision.to_classroom else None
                ),
                "already_decided": True,
                "final_outcome": decision.final_outcome,
                "override_reason": decision.override_reason,
            }
        )

    status_filter = (query_params.get("status") or "all").strip().lower()
    if status_filter not in {"all", "pending", "decided"}:
        _invalid("status", "Status filter must be all, pending, or decided.")
    if status_filter == "pending":
        rows = [item for item in rows if not item["already_decided"]]
    elif status_filter == "decided":
        rows = [item for item in rows if item["already_decided"]]

    search = (query_params.get("q") or "").strip().lower()
    if search:
        rows = [
            item
            for item in rows
            if search in item["full_name"].lower()
            or search in item["student_code"].lower()
            or search in item["from_classroom_name"].lower()
            or search in item["campus_name"].lower()
        ]

    rows.sort(key=lambda item: item["student_code"])
    total_filtered = len(rows)
    raw_page = query_params.get("page")
    raw_size = query_params.get("page_size")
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
        paged_rows = rows[start : start + page_size]
    else:
        page = 1
        page_size = max(1, total_filtered)
        total_pages = 1
        paged_rows = rows

    return {
        "from_academic_year": {"id": str(from_year.pk), "label": from_year.label},
        "to_academic_year": {"id": str(to_year.pk), "label": to_year.label},
        "pass_threshold": float(pass_threshold),
        "probation_floor": float(probation_floor),
        "target_year_classroom_count": len(target_classrooms),
        "target_year_classrooms": [_classroom_option_payload(room) for room in target_classrooms],
        "summary": counts,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total_filtered,
            "total_pages": total_pages,
        },
        "rows": paged_rows,
    }


def execute_promotions(payload, memberships, actor):
    """Atomically record PromotionDecisions and enroll/graduate students into to_year."""
    if not (_roles(memberships) & PROMOTION_ROLES):
        raise PermissionDenied("You do not have permission to execute promotions.")

    from_year_id = _parse_uuid(payload.get("from_academic_year_id"), "from_academic_year_id")
    to_year_id = _parse_uuid(payload.get("to_academic_year_id"), "to_academic_year_id")
    if from_year_id == to_year_id:
        _invalid(
            "to_academic_year_id",
            "Target academic year must differ from source academic year.",
        )

    set_as_current_year = bool(payload.get("set_as_current_year", False))
    if set_as_current_year and PRINCIPAL not in _roles(memberships):
        raise PermissionDenied("Only the Principal can switch the active academic year.")

    decisions_raw = payload.get("decisions")
    if not isinstance(decisions_raw, list) or not decisions_raw:
        _invalid("decisions", "Select at least one student to process.")

    pass_threshold = _parse_threshold(
        payload.get("pass_threshold"),
        default=_default_pass_threshold(),
    )

    from_year = AcademicYear.objects.filter(pk=from_year_id).first()
    if from_year is None:
        raise NotFound("Source academic year not found.")
    to_year = AcademicYear.objects.filter(pk=to_year_id).first()
    if to_year is None:
        raise NotFound("Target academic year not found.")

    parsed_items = []
    seen_students = set()
    to_classroom_ids = set()

    for entry in decisions_raw:
        if not isinstance(entry, dict):
            _invalid("decisions", "Each decision item must be an object.")
        student_id = _parse_uuid(entry.get("student_id"), "student_id")
        if student_id in seen_students:
            _invalid("decisions", "Duplicate student in promotion batch.")
        seen_students.add(student_id)

        final_outcome = str(entry.get("final_outcome") or "").strip()
        if final_outcome not in PromotionDecision.Outcome.values:
            _invalid("final_outcome", f"Invalid promotion outcome: {final_outcome}.")

        raw_to_classroom = entry.get("to_classroom_id")
        to_classroom_id = (
            _parse_uuid(raw_to_classroom, "to_classroom_id")
            if raw_to_classroom not in (None, "")
            else None
        )
        if to_classroom_id is not None:
            to_classroom_ids.add(to_classroom_id)

        override_reason = str(entry.get("override_reason") or "").strip()
        parsed_items.append(
            {
                "student_id": student_id,
                "final_outcome": final_outcome,
                "to_classroom_id": to_classroom_id,
                "override_reason": override_reason,
            }
        )

    _grades_by_id, next_grade_by_id = _grade_order_maps()
    role_label = _primary_role(memberships)

    with transaction.atomic():
        already_decided = PromotionDecision.objects.filter(
            from_academic_year=from_year,
            student_id__in=seen_students,
        ).exists()
        if already_decided:
            raise EnvelopeError(
                409,
                "already_promoted",
                "One or more selected students already have a promotion decision for this academic year.",
            )

        students_by_id = {
            row.pk: row
            for row in Student.objects.select_for_update(of=("self",))
            .filter(pk__in=seen_students)
            .select_related(
                "campus",
                "current_classroom",
                "current_classroom__grade_level",
                "current_classroom__homeroom_teacher",
            )
        }
        if len(students_by_id) != len(seen_students):
            raise NotFound("One or more students could not be found.")

        target_classrooms = {
            row.pk: row
            for row in Classroom.objects.filter(
                pk__in=to_classroom_ids,
                academic_year=to_year,
            ).select_related("campus", "grade_level")
        }
        if len(target_classrooms) != len(to_classroom_ids):
            _invalid(
                "to_classroom_id",
                "Every target classroom must belong to the target academic year.",
            )

        classroom_ids = {
            s.current_classroom_id
            for s in students_by_id.values()
            if s.current_classroom_id is not None
        }
        term_summaries = {
            (row.student_id, row.classroom_id): row
            for row in TermSummary.objects.filter(
                student_id__in=seen_students,
                classroom_id__in=classroom_ids,
            )
        }
        core_assignments = {}
        for asgn in ClassSubjectAssignment.objects.filter(
            classroom_id__in=classroom_ids,
            subject__code__in=CORE_SUBJECT_CODES,
        ).select_related("subject"):
            core_assignments.setdefault(asgn.classroom_id, []).append(asgn.subject)
        core_summaries = {
            (row.student_id, row.classroom_id, row.subject_id): row
            for row in SubjectSummary.objects.filter(
                student_id__in=seen_students,
                classroom_id__in=classroom_ids,
                subject__code__in=CORE_SUBJECT_CODES,
            )
        }

        outcome_counts = {
            PromotionDecision.Outcome.PROMOTED: 0,
            PromotionDecision.Outcome.PROBATION: 0,
            PromotionDecision.Outcome.RETAINED: 0,
            PromotionDecision.Outcome.GRADUATED: 0,
        }
        override_count = 0

        for item in parsed_items:
            student = students_by_id[item["student_id"]]
            from_classroom = student.current_classroom
            if from_classroom is None or from_classroom.academic_year_id != from_year.pk:
                _invalid(
                    "student_id",
                    f"{student.full_name} is not currently enrolled in {from_year.label}.",
                )
            if student.status not in ROSTER_STATUSES:
                _invalid(
                    "student_id",
                    f"{student.full_name} has status {student.status} and cannot be promoted.",
                )

            from_grade = from_classroom.grade_level
            final_outcome = item["final_outcome"]
            to_classroom = (
                target_classrooms[item["to_classroom_id"]]
                if item["to_classroom_id"] is not None
                else None
            )

            if from_grade.name == "Grade 12" and final_outcome == PromotionDecision.Outcome.PROMOTED:
                _invalid(
                    "final_outcome",
                    f"Grade 12 student {student.full_name} must be Graduated, Probation, or Retained.",
                )
            if from_grade.name != "Grade 12" and final_outcome == PromotionDecision.Outcome.GRADUATED:
                _invalid(
                    "final_outcome",
                    f"Only Grade 12 students can be marked Graduated ({student.full_name}).",
                )

            if final_outcome == PromotionDecision.Outcome.GRADUATED:
                to_classroom = None
            elif to_classroom is None:
                _invalid(
                    "to_classroom_id",
                    f"Select a target classroom in {to_year.label} for {student.full_name}.",
                )

            term = term_summaries.get((student.pk, from_classroom.pk))
            yearly_avg = _quantize(term.yearly_avg) if term and term.yearly_avg is not None else None
            core_results = []
            for subject in core_assignments.get(from_classroom.pk, []):
                subj_summary = core_summaries.get((student.pk, from_classroom.pk, subject.pk))
                subj_avg = (
                    _quantize(subj_summary.yearly_avg)
                    if subj_summary and subj_summary.yearly_avg is not None
                    else None
                )
                core_results.append((subject.code, subject.name, subj_avg))

            recommended_outcome, _failed_core, _reason = _classify_student(
                from_grade.name,
                yearly_avg,
                core_results,
                pass_threshold,
            )

            expected_grade = (
                from_grade
                if final_outcome == PromotionDecision.Outcome.RETAINED
                else next_grade_by_id.get(from_grade.pk)
            )
            grade_skipped = bool(
                to_classroom is not None
                and expected_grade is not None
                and to_classroom.grade_level_id != expected_grade.pk
            )
            is_overridden = (final_outcome != recommended_outcome) or grade_skipped
            if is_overridden and not item["override_reason"]:
                _invalid(
                    "override_reason",
                    f"An override reason is required for {student.full_name}.",
                )

            decision = PromotionDecision.objects.create(
                student=student,
                from_academic_year=from_year,
                to_academic_year=to_year,
                from_classroom=from_classroom,
                to_classroom=to_classroom,
                yearly_avg=yearly_avg,
                recommended_outcome=recommended_outcome,
                final_outcome=final_outcome,
                is_overridden=is_overridden,
                override_reason=item["override_reason"],
                decided_by=actor,
            )

            prior_status = student.status
            if from_classroom.homeroom_teacher_id is not None:
                student.last_homeroom_teacher = from_classroom.homeroom_teacher

            if final_outcome == PromotionDecision.Outcome.GRADUATED:
                student.current_classroom = None
                student.status = Student.Status.GRADUATED
            else:
                student.current_classroom = to_classroom
                student.campus = to_classroom.campus
                student.status = (
                    Student.Status.ACTIVE
                    if final_outcome == PromotionDecision.Outcome.PROMOTED
                    else Student.Status.AT_RISK
                )

            student.save(
                update_fields=[
                    "current_classroom",
                    "campus",
                    "last_homeroom_teacher",
                    "status",
                    "updated_at",
                ]
            )

            outcome_counts[final_outcome] += 1
            if is_overridden:
                override_count += 1
                write_audit_event(
                    actor=actor,
                    role=role_label,
                    campus_id=student.campus_id,
                    app_scope="demo",
                    module="promotions",
                    entity_type="student",
                    entity_id=student.pk,
                    action="promotion_override",
                    before_json={
                        "recommended_outcome": recommended_outcome,
                        "from_classroom_id": str(from_classroom.pk),
                        "status": prior_status,
                    },
                    after_json={
                        "promotion_decision_id": str(decision.pk),
                        "final_outcome": final_outcome,
                        "to_classroom_id": str(to_classroom.pk) if to_classroom else None,
                        "grade_skipped": grade_skipped,
                        "override_reason": item["override_reason"],
                    },
                    headline=f"Promotion override for {student.full_name}: {OUTCOME_LABELS[final_outcome]}",
                )

        if set_as_current_year:
            AcademicYear.objects.exclude(pk=to_year.pk).filter(is_current=True).update(
                is_current=False
            )
            if not to_year.is_current:
                to_year.is_current = True
                to_year.save(update_fields=["is_current", "updated_at"])
            config = SchoolConfig.objects.select_for_update().first()
            if config is not None:
                first_period = (
                    to_year.marking_periods.filter(code="P1").first()
                    or to_year.marking_periods.first()
                )
                config.academic_year = to_year
                config.active_marking_period = first_period
                config.save(
                    update_fields=["academic_year", "active_marking_period", "updated_at"]
                )

        write_audit_event(
            actor=actor,
            role=role_label,
            app_scope="demo",
            module="promotions",
            entity_type="academic_year",
            entity_id=to_year.pk,
            action="promotion_execute",
            after_json={
                "from_academic_year_id": str(from_year.pk),
                "to_academic_year_id": str(to_year.pk),
                "processed": len(parsed_items),
                "overrides": override_count,
                "outcomes": outcome_counts,
                "switched_current_year": set_as_current_year,
            },
            headline=f"Processed {len(parsed_items)} year-end promotions into {to_year.label}",
        )

    return {
        "from_academic_year_id": str(from_year.pk),
        "to_academic_year_id": str(to_year.pk),
        "processed_count": len(parsed_items),
        "override_count": override_count,
        "outcomes": outcome_counts,
        "switched_current_year": set_as_current_year,
    }


def _visible_campus_ids(memberships):
    granted = [row for row in memberships if row.role in PROMOTION_ROLES]
    if not granted or any(row.campus_id is None for row in granted):
        return None
    return {row.campus_id for row in granted if row.campus_id is not None}


def filtered_promotion_decisions(query_params, memberships):
    if not (_roles(memberships) & PROMOTION_ROLES):
        raise PermissionDenied("You do not have permission to view promotion decisions.")
    qs = PromotionDecision.objects.select_related(
        "student",
        "from_academic_year",
        "to_academic_year",
        "from_classroom",
        "to_classroom",
        "decided_by",
    )
    campus_ids = _visible_campus_ids(memberships)
    if campus_ids is not None:
        qs = qs.filter(student__campus_id__in=campus_ids)
    from_year_id = str(query_params.get("from_academic_year") or "").strip()
    if from_year_id:
        qs = qs.filter(from_academic_year_id=_parse_uuid(from_year_id, "from_academic_year"))
    to_year_id = str(query_params.get("to_academic_year") or "").strip()
    if to_year_id:
        qs = qs.filter(to_academic_year_id=_parse_uuid(to_year_id, "to_academic_year"))
    outcome = str(query_params.get("outcome") or "").strip()
    if outcome:
        if outcome not in PromotionDecision.Outcome.values:
            _invalid("outcome", "Outcome must be promoted, probation, retained, or graduated.")
        qs = qs.filter(final_outcome=outcome)
    overridden_raw = str(query_params.get("overridden_only") or "").strip().lower()
    if overridden_raw in {"true", "1", "yes"}:
        qs = qs.filter(is_overridden=True)
    q = str(query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(student__full_name__icontains=q)
            | Q(student__student_code__icontains=q)
            | Q(override_reason__icontains=q)
        )
    return qs


def promotion_decision_payload(row):
    return {
        "id": str(row.pk),
        "student_id": str(row.student_id),
        "student_code": row.student.student_code,
        "student_name": row.student.full_name,
        "from_academic_year_id": str(row.from_academic_year_id),
        "from_academic_year_label": row.from_academic_year.label,
        "to_academic_year_id": str(row.to_academic_year_id),
        "to_academic_year_label": row.to_academic_year.label,
        "from_classroom_id": None if row.from_classroom_id is None else str(row.from_classroom_id),
        "from_classroom": None if row.from_classroom is None else row.from_classroom.display_name,
        "to_classroom_id": None if row.to_classroom_id is None else str(row.to_classroom_id),
        "to_classroom": None if row.to_classroom is None else row.to_classroom.display_name,
        "yearly_avg": None if row.yearly_avg is None else str(row.yearly_avg),
        "recommended_outcome": row.recommended_outcome,
        "recommended_label": OUTCOME_LABELS.get(row.recommended_outcome, row.recommended_outcome),
        "final_outcome": row.final_outcome,
        "final_label": OUTCOME_LABELS.get(row.final_outcome, row.final_outcome),
        "is_overridden": row.is_overridden,
        "override_reason": row.override_reason,
        "decided_by_id": None if row.decided_by_id is None else str(row.decided_by_id),
        "decided_by_name": (
            ""
            if row.decided_by is None
            else (row.decided_by.display_name or row.decided_by.email or "")
        ),
        "created_at": row.created_at.isoformat(),
    }


def export_promotion_decisions_csv(query_params, memberships):
    rows = filtered_promotion_decisions(query_params, memberships)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Student Code",
            "Student Name",
            "From Year",
            "To Year",
            "From Classroom",
            "To Classroom",
            "Yearly Avg",
            "Recommended Outcome",
            "Final Outcome",
            "Overridden",
            "Override Reason",
            "Decided By",
            "Decided At",
        ]
    )
    for row in rows:
        item = promotion_decision_payload(row)
        writer.writerow(
            [
                item["student_code"],
                item["student_name"],
                item["from_academic_year_label"],
                item["to_academic_year_label"],
                item["from_classroom"] or "",
                item["to_classroom"] or "",
                item["yearly_avg"] or "",
                item["recommended_label"],
                item["final_label"],
                "Yes" if item["is_overridden"] else "No",
                item["override_reason"],
                item["decided_by_name"],
                item["created_at"],
            ]
        )
    return buf.getvalue()
