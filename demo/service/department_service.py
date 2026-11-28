"""Senior-high department catalog."""

from rest_framework.exceptions import ValidationError

from demo.models import Classroom, Department

SEEDED_DEPARTMENTS = (
    ("General Science", 1),
    ("General Arts", 2),
    ("Business", 3),
    ("Technical & Vocational", 4),
    ("Home Economics", 5),
    ("Agriculture", 6),
    ("Visual Arts", 7),
)


def ensure_departments():
    for name, order in SEEDED_DEPARTMENTS:
        Department.objects.get_or_create(
            name=name,
            defaults={"sort_order": order},
        )


def list_departments():
    ensure_departments()
    return [department_payload(row) for row in Department.objects.all()]


def get_department(department_id):
    return Department.objects.filter(pk=department_id).first()


def create_department(payload):
    name = _name(payload.get("name"))
    if Department.objects.filter(name__iexact=name).exists():
        _invalid("name", "A department with this name already exists.")
    order = _sort_order(payload.get("sort_order"))
    if order is None:
        latest = Department.objects.order_by("-sort_order").values_list("sort_order", flat=True).first()
        order = (latest or 0) + 1
    row = Department.objects.create(name=name, sort_order=order)
    return department_payload(row)


def update_department(department, payload):
    if "name" in payload:
        name = _name(payload.get("name"))
        clash = Department.objects.filter(name__iexact=name).exclude(pk=department.pk).exists()
        if clash:
            _invalid("name", "A department with this name already exists.")
        department.name = name
    if "sort_order" in payload:
        order = _sort_order(payload.get("sort_order"))
        if order is None:
            _invalid("sort_order", "Sort order must be a number.")
        department.sort_order = order
    department.save()
    return department_payload(department)


def delete_department(department):
    if Classroom.objects.filter(department=department).exists():
        _invalid("department", "Move or remove classes before deleting this department.")
    department.delete()


def department_payload(row):
    return {
        "id": str(row.pk),
        "name": row.name,
        "sort_order": row.sort_order,
        "updated_at": row.updated_at.isoformat(),
    }


def _name(raw):
    if raw is None or not isinstance(raw, str):
        _invalid("name", "Department name is required.")
    value = raw.strip()
    if not value:
        _invalid("name", "Department name is required.")
    if len(value) > 120:
        _invalid("name", "Department name is too long.")
    return value


def _sort_order(raw):
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        _invalid("sort_order", "Sort order must be a number.")
    if value < 0:
        _invalid("sort_order", "Sort order must be zero or greater.")
    return value


def _invalid(field, message):
    raise ValidationError({field: [message]})
