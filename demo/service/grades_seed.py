"""Idempotent gradebook, period lock, WAEC readiness, and promotion seed."""

from decimal import Decimal
from uuid import uuid4

from django.db import transaction

from demo.models import (
    AcademicYear,
    ClassSubjectAssignment,
    Classroom,
    GradeEntry,
    MarkingPeriod,
    SchoolConfig,
    Student,
    Subject,
    SubjectSummary,
    TermSummary,
    WaecCandidate,
)
from demo.service.class_service import ensure_subjects
from demo.service.grading_service import (
    PERIOD_CODES,
    ROSTER_STATUSES,
    SEM1_CODES,
    SEM2_CODES,
    _quantize,
    _rank_value,
    _standing_for,
    competition_ranks,
    semester_average,
    yearly_average,
)
from demo.service.waec_service import apply_readiness

BATCH = 2000
SEM1_LOCK_CODES = ("P1", "P2", "P3", "SEM1_EXAM")

EARLY_CODES = ("mathematics", "english-language", "general-science", "social-studies")
ELEM_CODES = (
    "mathematics",
    "english-language",
    "general-science",
    "social-studies",
    "liberian-history",
    "french",
)
JHS_CODES = (
    "mathematics",
    "english-language",
    "general-science",
    "social-studies",
    "liberian-history",
    "literature",
    "french",
    "computer-science",
)
SHS_CODES = (
    "mathematics",
    "english-language",
    "physics",
    "chemistry",
    "biology",
    "liberian-history",
    "literature",
    "economics",
    "computer-science",
    "waec-practical-labs",
)


def _subject_codes_for_grade(grade_name):
    if grade_name in {"Nursery", "ABC", "K1", "K2"}:
        return EARLY_CODES
    if grade_name in {"Grade 1", "Grade 2", "Grade 3", "Grade 4", "Grade 5", "Grade 6"}:
        return ELEM_CODES
    if grade_name == "Grade 9":
        return JHS_CODES + ("waec-practical-labs",)
    if grade_name in {"Grade 7", "Grade 8"}:
        return JHS_CODES
    return SHS_CODES


def _ensure_classroom_subjects(classrooms):
    ensure_subjects()
    subjects_by_code = {s.code: s for s in Subject.objects.all()}
    assigned_classroom_ids = set(
        ClassSubjectAssignment.objects.filter(classroom__in=classrooms)
        .values_list("classroom_id", flat=True)
        .distinct()
    )
    to_create = []
    for classroom in classrooms:
        if classroom.pk in assigned_classroom_ids:
            continue
        for code in _subject_codes_for_grade(classroom.grade_level.name):
            subject = subjects_by_code.get(code)
            if subject is None:
                continue
            to_create.append(
                ClassSubjectAssignment(
                    id=uuid4(),
                    classroom=classroom,
                    subject=subject,
                    teacher=classroom.homeroom_teacher,
                )
            )
    if to_create:
        ClassSubjectAssignment.objects.bulk_create(
            to_create, ignore_conflicts=True, batch_size=BATCH
        )
    return len(to_create)


def _score_for(student_index, subject_index, period_index):
    """Return a deterministic 0-100 Decimal score producing mixed standings."""
    bucket = student_index % 10
    if bucket in (0, 1):
        base = 90
        delta = ((subject_index + period_index) % 5) - 2
    elif bucket in (2, 3, 4, 5, 6):
        base = 78
        delta = ((subject_index + period_index) % 5) - 2
    elif bucket in (7, 8):
        base = 67
        delta = ((subject_index + period_index) % 3) - 1
    else:
        base = 58
        delta = ((subject_index + period_index) % 5) - 2
    value = max(0, min(100, base + delta))
    return Decimal(value).quantize(Decimal("0.01"))


def _lock_semester_one(academic_year):
    return MarkingPeriod.objects.filter(
        academic_year=academic_year,
        code__in=SEM1_LOCK_CODES,
        is_locked=False,
    ).update(is_locked=True)


def _ensure_next_academic_year(current_year):
    """Ensure a non-current target year exists for Promotion Preview."""
    parts = current_year.label.split("/")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        next_label = f"{int(parts[0]) + 1}/{int(parts[1]) + 1}"
    else:
        next_label = "2027/2028"
    _year, created = AcademicYear.objects.get_or_create(
        label=next_label,
        defaults={"is_current": False},
    )
    return 1 if created else 0


def _backfill_waec_candidates(pass_threshold):
    """Ensure existing Grade 9 / Grade 12 candidates have mock_avg and readiness."""
    candidates = list(
        WaecCandidate.objects.filter(mock_avg__isnull=True).order_by("student_id")
    )
    if not candidates:
        return 0
    for index, candidate in enumerate(candidates):
        candidate.mock_avg = Decimal("62.0") + Decimal(index % 30)
        apply_readiness(candidate, pass_threshold=pass_threshold)
    WaecCandidate.objects.bulk_update(
        candidates,
        ["mock_avg", "readiness_status"],
        batch_size=500,
    )
    return len(candidates)


def _seed_classroom_grades(classroom, period_by_code, config):
    roster = list(
        Student.objects.filter(
            current_classroom=classroom,
            status__in=ROSTER_STATUSES,
        ).order_by("student_code")
    )
    if not roster:
        return 0, 0, 0

    subject_ids = list(
        ClassSubjectAssignment.objects.filter(classroom=classroom)
        .order_by("subject__sort_order", "subject__name")
        .values_list("subject_id", flat=True)
    )
    if not subject_ids:
        return 0, 0, 0

    existing_entries = {
        (student_id, subject_id, period_id): score
        for student_id, subject_id, period_id, score in GradeEntry.objects.filter(
            classroom=classroom
        ).values_list("student_id", "subject_id", "marking_period_id", "score")
    }

    entries_to_create = []
    subject_summaries_to_create = []
    term_payloads = []

    for sub_idx, subject_id in enumerate(subject_ids):
        sub_rows = []
        for stu_idx, student in enumerate(roster):
            scores_by_code = {}
            for per_idx, code in enumerate(PERIOD_CODES):
                period = period_by_code.get(code)
                if period is None:
                    continue
                key = (student.pk, subject_id, period.pk)
                existing_score = existing_entries.get(key)
                if existing_score is None:
                    score = _score_for(stu_idx, sub_idx, per_idx)
                    entries_to_create.append(
                        GradeEntry(
                            id=uuid4(),
                            student=student,
                            classroom=classroom,
                            subject_id=subject_id,
                            marking_period=period,
                            score=score,
                        )
                    )
                    scores_by_code[code] = score
                else:
                    scores_by_code[code] = existing_score

            sem1 = semester_average(
                scores_by_code,
                SEM1_CODES,
                config.marking_period_weight,
                config.semester_exam_weight,
            )
            sem2 = semester_average(
                scores_by_code,
                SEM2_CODES,
                config.marking_period_weight,
                config.semester_exam_weight,
            )
            yearly = yearly_average(sem1, sem2)
            standing_avg = yearly if yearly is not None else (sem1 if sem1 is not None else sem2)
            sub_rows.append(
                {
                    "student": student,
                    "subject_id": subject_id,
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

        ranks = competition_ranks([row["rank_value"] for row in sub_rows])
        for idx, row in enumerate(sub_rows):
            subject_summaries_to_create.append(
                SubjectSummary(
                    id=uuid4(),
                    student=row["student"],
                    classroom=classroom,
                    subject_id=row["subject_id"],
                    sem1_avg=row["sem1_avg"],
                    sem2_avg=row["sem2_avg"],
                    yearly_avg=row["yearly_avg"],
                    rank=ranks[idx],
                    standing=row["standing"],
                )
            )
            row["rank"] = ranks[idx]

    by_student = {}
    for row in subject_summaries_to_create:
        by_student.setdefault(row.student_id, []).append(row)

    for student in roster:
        rows = by_student.get(student.pk, [])
        if not rows:
            continue
        sem1_vals = [r.sem1_avg for r in rows if r.sem1_avg is not None]
        sem2_vals = [r.sem2_avg for r in rows if r.sem2_avg is not None]
        yearly_vals = [r.yearly_avg for r in rows if r.yearly_avg is not None]
        sem1 = _quantize(sum(sem1_vals) / Decimal(len(sem1_vals))) if sem1_vals else None
        sem2 = _quantize(sum(sem2_vals) / Decimal(len(sem2_vals))) if sem2_vals else None
        yearly = _quantize(sum(yearly_vals) / Decimal(len(yearly_vals))) if yearly_vals else None
        standing = _standing_for(
            yearly,
            config.pass_threshold,
            config.honor_roll_threshold,
        )
        term_payloads.append(
            {
                "student": student,
                "sem1_avg": sem1,
                "sem2_avg": sem2,
                "yearly_avg": yearly,
                "standing": standing,
            }
        )

    ranked = [p for p in term_payloads if p["yearly_avg"] is not None]
    ranks = competition_ranks([p["yearly_avg"] for p in ranked]) if ranked else []
    term_summaries_to_create = [
        TermSummary(
            id=uuid4(),
            student=p["student"],
            classroom=classroom,
            sem1_avg=p["sem1_avg"],
            sem2_avg=p["sem2_avg"],
            yearly_avg=p["yearly_avg"],
            rank=ranks[idx],
            standing=p["standing"],
        )
        for idx, p in enumerate(ranked)
    ]

    if entries_to_create:
        GradeEntry.objects.bulk_create(
            entries_to_create, ignore_conflicts=True, batch_size=BATCH
        )
    if subject_summaries_to_create:
        SubjectSummary.objects.bulk_create(
            subject_summaries_to_create, ignore_conflicts=True, batch_size=BATCH
        )
    if term_summaries_to_create:
        TermSummary.objects.bulk_create(
            term_summaries_to_create, ignore_conflicts=True, batch_size=BATCH
        )

    return (
        len(entries_to_create),
        len(subject_summaries_to_create),
        len(term_summaries_to_create),
    )


def seed_grades_domain():
    """Idempotently seed grades, summaries, Semester 1 locks, and target promotion year."""
    config = SchoolConfig.objects.select_related("academic_year").first()
    if config is None or config.academic_year is None:
        return {"skipped": "school_profile"}

    year = config.academic_year
    period_by_code = {
        row.code: row for row in MarkingPeriod.objects.filter(academic_year=year)
    }
    if not period_by_code:
        return {"skipped": "marking_periods"}

    with transaction.atomic():
        locked_periods = _lock_semester_one(year)
        next_years_created = _ensure_next_academic_year(year)
        waec_backfilled = _backfill_waec_candidates(config.pass_threshold)

        seeded_classroom_ids = set(
            TermSummary.objects.filter(classroom__academic_year=year)
            .values_list("classroom_id", flat=True)
            .distinct()
        )
        classrooms = list(
            Classroom.objects.filter(academic_year=year)
            .exclude(pk__in=seeded_classroom_ids)
            .select_related("grade_level", "homeroom_teacher")
            .order_by("campus__name", "grade_level__sort_order", "section_name")
        )
        assignments_created = _ensure_classroom_subjects(classrooms)

        entries_created = 0
        subject_summaries_created = 0
        term_summaries_created = 0
        for classroom in classrooms:
            e_count, s_count, t_count = _seed_classroom_grades(
                classroom, period_by_code, config
            )
            entries_created += e_count
            subject_summaries_created += s_count
            term_summaries_created += t_count

    return {
        "locked_periods": locked_periods,
        "next_years_created": next_years_created,
        "waec_backfilled": waec_backfilled,
        "assignments_created": assignments_created,
        "classrooms_seeded": len(classrooms),
        "grade_entries": entries_created,
        "subject_summaries": subject_summaries_created,
        "term_summaries": term_summaries_created,
    }
