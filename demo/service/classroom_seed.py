"""Shared seeded classroom pattern for ensure_classrooms and backfill."""

from django.db.models import Q

from demo.models import Classroom, Department, Student
from demo.service.class_service import DEFAULT_CAPACITY, SENIOR_HIGH
from demo.service.department_service import SEEDED_DEPARTMENTS, ensure_departments

JUNIOR_SECTIONS = ("A", "B")
SCIENCE = "General Science"
ARTS = "General Arts"


def campus_capacity(campus):
    return 60 if campus.code == "gardnersville" else 120


def classroom_order():
    return (
        "grade_level__sort_order",
        "department__sort_order",
        "section_name",
    )


def ensure_seeded_classrooms(campus, year):
    """Create or repair classrooms for the grades this campus serves."""
    ensure_departments()
    departments = {row.name: row for row in Department.objects.all()}
    capacity = max(DEFAULT_CAPACITY, campus_capacity(campus))
    created = 0
    for grade in campus.grades_served.order_by("sort_order"):
        if grade.name in SENIOR_HIGH:
            created += _ensure_senior_rooms(campus, year, grade, departments, capacity)
        else:
            created += _ensure_junior_rooms(campus, year, grade, capacity)
    return created


def _ensure_junior_rooms(campus, year, grade, capacity):
    created = 0
    for section in JUNIOR_SECTIONS:
        room_label = _junior_room_label(grade.name, section)
        classroom, was_created = Classroom.objects.get_or_create(
            campus=campus,
            academic_year=year,
            grade_level=grade,
            section_name=section,
            department=None,
            defaults={
                "capacity": capacity,
                "room_label": room_label,
                "homeroom_teacher": None,
                "session": Classroom.Session.MORNING,
            },
        )
        if was_created:
            created += 1
            continue
        updates = []
        if classroom.capacity < capacity:
            classroom.capacity = capacity
            updates.append("capacity")
        if classroom.room_label != room_label:
            classroom.room_label = room_label
            updates.append("room_label")
        if classroom.session != Classroom.Session.MORNING:
            classroom.session = Classroom.Session.MORNING
            updates.append("session")
        if classroom.department_id is not None:
            classroom.department = None
            updates.append("department")
        if updates:
            updates.append("updated_at")
            classroom.save(update_fields=updates)
    return created


def _ensure_senior_rooms(campus, year, grade, departments, capacity):
    created = 0
    for department in _departments_for_grade(grade.name, departments):
        session = _session_for(campus, grade.name, department)
        room_label = _senior_room_label(grade.name, department.name)
        classroom, was_created = _find_or_claim_senior(
            campus, year, grade, department, capacity, session, room_label
        )
        if was_created:
            created += 1
        else:
            _apply_senior_fields(classroom, department, session, capacity, room_label)
        _dedupe_department_rooms(campus, year, grade, department, classroom)
    return created


def _departments_for_grade(grade_name, departments):
    if grade_name == "Grade 11":
        names = [name for name, _order in SEEDED_DEPARTMENTS]
    else:
        names = [SCIENCE, ARTS]
    return [departments[name] for name in names if name in departments]


def _session_for(campus, grade_name, department):
    if (
        campus.code == "paynesville"
        and grade_name == "Grade 11"
        and department.name == SCIENCE
    ):
        return Classroom.Session.EVENING
    return Classroom.Session.MORNING


def _find_or_claim_senior(campus, year, grade, department, capacity, session, room_label):
    blank = Classroom.objects.filter(
        campus=campus,
        academic_year=year,
        grade_level=grade,
        department=department,
        section_name="",
    ).first()
    if blank is not None:
        return blank, False

    existing = (
        Classroom.objects.filter(
            campus=campus,
            academic_year=year,
            grade_level=grade,
            department=department,
        )
        .order_by("section_name")
        .first()
    )
    if existing is not None:
        return existing, False

    claim_section = None
    if department.name == SCIENCE:
        claim_section = "A"
    elif department.name == ARTS:
        claim_section = "B"
    if claim_section is not None:
        claimed = (
            Classroom.objects.filter(
                campus=campus,
                academic_year=year,
                grade_level=grade,
                section_name=claim_section,
            )
            .filter(Q(department__isnull=True) | Q(department=department))
            .first()
        )
        if claimed is not None:
            return claimed, False

    classroom = Classroom.objects.create(
        campus=campus,
        academic_year=year,
        grade_level=grade,
        section_name="",
        session=session,
        department=department,
        capacity=capacity,
        room_label=room_label,
        homeroom_teacher=None,
    )
    return classroom, True


def _apply_senior_fields(classroom, department, session, capacity, room_label):
    updates = []
    if classroom.section_name != "":
        classroom.section_name = ""
        updates.append("section_name")
    if classroom.department_id != department.pk:
        classroom.department = department
        updates.append("department")
    if classroom.session != session:
        classroom.session = session
        updates.append("session")
    if classroom.capacity < capacity:
        classroom.capacity = capacity
        updates.append("capacity")
    if classroom.room_label != room_label:
        classroom.room_label = room_label
        updates.append("room_label")
    if updates:
        updates.append("updated_at")
        classroom.save(update_fields=updates)


def _dedupe_department_rooms(campus, year, grade, department, keep):
    extras = list(
        Classroom.objects.filter(
            campus=campus,
            academic_year=year,
            grade_level=grade,
            department=department,
        ).exclude(pk=keep.pk)
    )
    if not extras:
        return
    extra_ids = [row.pk for row in extras]
    Student.objects.filter(current_classroom_id__in=extra_ids).update(
        current_classroom=keep
    )
    Classroom.objects.filter(pk__in=extra_ids).delete()


def _junior_room_label(grade_name, section):
    if grade_name.startswith("Grade "):
        number = grade_name.split(" ", 1)[1]
        return f"{number}{section}"
    return f"{grade_name} {section}"


def _senior_room_label(grade_name, department_name):
    if grade_name.startswith("Grade "):
        number = grade_name.split(" ", 1)[1]
        return f"{number} {department_name}"
    return f"{grade_name} {department_name}"


def evening_science_classroom(campus, year=None):
    """Paynesville Grade 11 General Science (Evening)."""
    query = Classroom.objects.filter(
        campus=campus,
        grade_level__name="Grade 11",
        department__name=SCIENCE,
        section_name="",
    )
    if year is not None:
        query = query.filter(academic_year=year)
    return query.first()
