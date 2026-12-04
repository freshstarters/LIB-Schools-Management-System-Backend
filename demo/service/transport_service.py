"""Campus school bus routes, ordered stops, and student route assignments."""

from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q
from django.utils.dateparse import parse_time
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    SUPPORT,
    TEACHER,
)
from core.helpers.phone import InvalidLiberianPhone, normalize_liberian_phone
from core.service.audit_service import write_audit_event
from demo.models import (
    AcademicYear,
    BusRoute,
    BusStop,
    Campus,
    SchoolConfig,
    Student,
    StudentBusAssignment,
    StudentGuardianLink,
)

WRITE_ROLES = frozenset({PRINCIPAL, SUPPORT})
STAFF_READ_ROLES = frozenset({PRINCIPAL, REGISTRAR, TEACHER, SUPPORT})
PORTAL_ROLES = frozenset({PARENT, STUDENT})
READ_ROLES = STAFF_READ_ROLES | PORTAL_ROLES
ENROLLED_STATUSES = frozenset(
    {
        Student.Status.ACTIVE,
        Student.Status.HONOR_ROLL,
        Student.Status.AT_RISK,
    }
)


def _roles(memberships):
    return {row.role for row in memberships}


def _actor_role(memberships, preferred=()):
    held = _roles(memberships)
    for role in preferred:
        if role in held:
            return role
    for role in (PRINCIPAL, SUPPORT, REGISTRAR, TEACHER, PARENT, STUDENT):
        if role in held:
            return role
    return ""


def _actor_name(actor):
    if actor is None:
        return "System"
    return (
        getattr(actor, "display_name", None) or getattr(actor, "email", "") or "Staff"
    ).strip()


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _bool(raw, default=False):
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _required_text(raw, field, *, max_length=160):
    text = str(raw or "").strip()
    if not text:
        _invalid(field, f"{field.replace('_', ' ').capitalize()} is required.")
    if len(text) > max_length:
        _invalid(field, f"Keep {field.replace('_', ' ')} under {max_length} characters.")
    return text


def _optional_text(raw, field, *, max_length=120):
    text = str(raw or "").strip()
    if len(text) > max_length:
        _invalid(field, f"Keep {field.replace('_', ' ')} under {max_length} characters.")
    return text


def _phone(raw, field):
    try:
        return normalize_liberian_phone(str(raw or ""))
    except InvalidLiberianPhone as exc:
        _invalid(field, str(exc))


def _optional_phone(raw, field):
    text = str(raw or "").strip()
    if not text:
        return ""
    return _phone(text, field)


def _positive_int(raw, field, *, minimum=1):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")
    if value < minimum:
        _invalid(field, f"{field.replace('_', ' ').capitalize()} must be at least {minimum}.")
    return value


def _optional_time(raw, field):
    if raw in (None, ""):
        return None
    text = str(raw).strip()
    parsed = parse_time(text)
    if parsed is None:
        _invalid(field, "Enter a valid time in HH:MM format.")
    return parsed


def _format_time(value):
    if value is None:
        return None
    return value.strftime("%H:%M")


def _campus_ids_for(memberships, allowed_roles):
    if any(row.campus_id is None and row.role in allowed_roles for row in memberships):
        return None
    campus_ids = [
        row.campus_id
        for row in memberships
        if row.role in allowed_roles and row.campus_id is not None
    ]
    return campus_ids or None


def _is_staff_reader(memberships):
    return bool(_roles(memberships).intersection(STAFF_READ_ROLES))


def _assert_read(memberships):
    if not _roles(memberships).intersection(READ_ROLES):
        raise PermissionDenied()


def _assert_write(memberships, campus_id=None):
    roles = _roles(memberships)
    if not roles.intersection(WRITE_ROLES):
        raise PermissionDenied()
    if PRINCIPAL in roles:
        return
    if campus_id is not None:
        allowed = _campus_ids_for(memberships, WRITE_ROLES)
        if allowed is not None and campus_id not in allowed:
            raise PermissionDenied()


def _student_for_user(actor):
    if actor is None:
        return None
    return Student.objects.select_related("campus").filter(user_id=actor.pk).first()


def _linked_students_for_parent(actor):
    if actor is None:
        return []
    student_ids = list(
        StudentGuardianLink.objects.filter(guardian__user_id=actor.pk).values_list(
            "student_id", flat=True
        )
    )
    if not student_ids:
        return []
    return list(
        Student.objects.select_related("campus").filter(pk__in=student_ids)
    )


def current_academic_year():
    config = SchoolConfig.objects.select_related("academic_year").first()
    if config is not None and config.academic_year is not None:
        return config.academic_year
    year = AcademicYear.objects.filter(is_current=True).first()
    if year is not None:
        return year
    return AcademicYear.objects.order_by("-label").first()


def resolve_academic_year(year_id=None):
    if year_id not in (None, ""):
        uid = _parse_uuid(year_id, "academic_year_id")
        year = AcademicYear.objects.filter(pk=uid).first()
        if year is None:
            _invalid("academic_year_id", "Academic year not found.")
        return year
    year = current_academic_year()
    if year is None:
        _invalid("academic_year_id", "No active academic year configured.")
    return year


def is_read_only_year(year):
    if year.is_current:
        return False
    active = current_academic_year()
    if active is None:
        return False
    return year.label < active.label


def academic_year_meta(year):
    return {
        "id": str(year.pk),
        "label": year.label,
        "is_current": year.is_current,
        "is_read_only": is_read_only_year(year),
    }


def _assert_editable_year(year):
    if is_read_only_year(year):
        _invalid(
            "academic_year_id",
            f"Academic year {year.label} is read-only for bus assignments.",
        )


def stop_payload(stop, *, rider_count=None):
    data = {
        "id": str(stop.pk),
        "order": stop.order,
        "stop_name": stop.stop_name,
        "pickup_time": _format_time(stop.pickup_time),
        "dropoff_time": _format_time(stop.dropoff_time),
    }
    if rider_count is not None:
        data["rider_count"] = rider_count
    return data


def assignment_payload(assignment):
    student = assignment.student
    classroom = student.current_classroom
    route = assignment.route
    stop = assignment.stop
    approver = assignment.over_capacity_approved_by
    return {
        "id": str(assignment.pk),
        "student_id": str(student.pk),
        "student_code": student.student_code,
        "student_name": student.full_name,
        "classroom_name": classroom.display_name if classroom else None,
        "campus_id": str(route.campus_id),
        "campus_name": route.campus.name,
        "route_id": str(route.pk),
        "route_code": route.code,
        "route_name": route.name,
        "route_is_active": route.is_active,
        "vehicle_plate": route.vehicle_plate,
        "seat_capacity": route.seat_capacity,
        "driver_name": route.driver_name,
        "driver_phone": route.driver_phone,
        "conductor_name": route.conductor_name,
        "conductor_phone": route.conductor_phone,
        "stop_id": str(stop.pk),
        "stop_order": stop.order,
        "stop_name": stop.stop_name,
        "pickup_time": _format_time(stop.pickup_time),
        "dropoff_time": _format_time(stop.dropoff_time),
        "academic_year_id": str(assignment.academic_year_id),
        "academic_year_label": assignment.academic_year.label,
        "over_capacity_approved": approver is not None,
        "over_capacity_approved_by_name": (
            _actor_name(approver) if approver is not None else None
        ),
        "updated_at": assignment.updated_at.isoformat(),
    }


def student_bus_summary_payload(assignment):
    if assignment is None:
        return None
    route = assignment.route
    stop = assignment.stop
    approver = assignment.over_capacity_approved_by
    return {
        "id": str(assignment.pk),
        "route_id": str(route.pk),
        "route_code": route.code,
        "route_name": route.name,
        "route_is_active": route.is_active,
        "vehicle_plate": route.vehicle_plate,
        "campus_id": str(route.campus_id),
        "campus_name": route.campus.name,
        "driver_name": route.driver_name,
        "driver_phone": route.driver_phone,
        "conductor_name": route.conductor_name,
        "conductor_phone": route.conductor_phone,
        "stop_id": str(stop.pk),
        "stop_order": stop.order,
        "stop_name": stop.stop_name,
        "pickup_time": _format_time(stop.pickup_time),
        "dropoff_time": _format_time(stop.dropoff_time),
        "academic_year_id": str(assignment.academic_year_id),
        "academic_year_label": assignment.academic_year.label,
        "over_capacity_approved": approver is not None,
        "over_capacity_approved_by_name": (
            _actor_name(approver) if approver is not None else None
        ),
    }


def route_payload(route, *, assigned_count=0, include_stops=True, include_counts=True):
    stops = list(route.stops.all())
    data = {
        "id": str(route.pk),
        "campus_id": str(route.campus_id),
        "campus_name": route.campus.name,
        "code": route.code,
        "name": route.name,
        "vehicle_plate": route.vehicle_plate,
        "seat_capacity": route.seat_capacity,
        "driver_name": route.driver_name,
        "driver_phone": route.driver_phone,
        "conductor_name": route.conductor_name,
        "conductor_phone": route.conductor_phone,
        "is_active": route.is_active,
        "stops_count": len(stops),
        "updated_at": route.updated_at.isoformat(),
    }
    if include_counts:
        data["assigned_count"] = assigned_count
        data["is_full"] = assigned_count >= route.seat_capacity
        data["is_over_capacity"] = assigned_count > route.seat_capacity
    if include_stops:
        data["stops"] = [stop_payload(stop) for stop in stops]
    return data


def _portal_campus_and_route_ids(memberships, actor, year):
    roles = _roles(memberships)
    campus_ids = set()
    assigned_route_ids = set()
    if PARENT in roles:
        children = _linked_students_for_parent(actor)
        campus_ids.update(child.campus_id for child in children)
        if children:
            assigned_route_ids.update(
                StudentBusAssignment.objects.filter(
                    student_id__in=[child.pk for child in children],
                    academic_year=year,
                ).values_list("route_id", flat=True)
            )
    if STUDENT in roles:
        student = _student_for_user(actor)
        if student is not None:
            campus_ids.add(student.campus_id)
            assigned_route_ids.update(
                StudentBusAssignment.objects.filter(
                    student_id=student.pk,
                    academic_year=year,
                ).values_list("route_id", flat=True)
            )
    return campus_ids, assigned_route_ids


def _routes_base_queryset(memberships, actor, year):
    query = BusRoute.objects.select_related("campus").prefetch_related(
        Prefetch("stops", queryset=BusStop.objects.order_by("order", "stop_name"))
    )
    if _is_staff_reader(memberships):
        campus_ids = _campus_ids_for(memberships, STAFF_READ_ROLES)
        if campus_ids is not None:
            query = query.filter(campus_id__in=campus_ids)
        return query.annotate(
            assigned_count=Count(
                "assignments",
                filter=Q(assignments__academic_year=year),
                distinct=True,
            )
        )
    campus_ids, assigned_route_ids = _portal_campus_and_route_ids(
        memberships, actor, year
    )
    if not campus_ids and not assigned_route_ids:
        return BusRoute.objects.none()
    return query.filter(
        (Q(campus_id__in=campus_ids) & Q(is_active=True))
        | Q(pk__in=assigned_route_ids)
    ).distinct()


def list_routes_queryset(params, memberships, actor):
    _assert_read(memberships)
    year = resolve_academic_year(params.get("academic_year"))
    query = _routes_base_queryset(memberships, actor, year)

    campus = (params.get("campus") or "").strip()
    if campus:
        query = query.filter(campus_id=campus)

    status_filter = (params.get("status") or "").strip().lower()
    if status_filter == "active":
        query = query.filter(is_active=True)
    elif status_filter == "inactive":
        query = query.filter(is_active=False)

    search = (params.get("search") or "").strip()
    if search:
        query = query.filter(
            Q(code__icontains=search)
            | Q(name__icontains=search)
            | Q(vehicle_plate__icontains=search)
            | Q(driver_name__icontains=search)
            | Q(conductor_name__icontains=search)
            | Q(stops__stop_name__icontains=search)
        ).distinct()

    return query, year


def routes_summary(memberships, actor, year):
    if not _is_staff_reader(memberships):
        return None
    base = _routes_base_queryset(memberships, actor, year)
    rows = list(base)
    active_rows = [row for row in rows if row.is_active]
    total_seats = sum(row.seat_capacity for row in active_rows)
    assigned_students = sum(getattr(row, "assigned_count", 0) for row in rows)
    at_or_over = sum(
        1
        for row in active_rows
        if getattr(row, "assigned_count", 0) >= row.seat_capacity
    )
    return {
        "total_routes": len(rows),
        "active_routes": len(active_rows),
        "total_seats": total_seats,
        "assigned_students": assigned_students,
        "at_or_over_capacity_routes": at_or_over,
    }


def get_route_detail(route_id, params, memberships, actor):
    _assert_read(memberships)
    uid = _parse_uuid(route_id, "route_id")
    year = resolve_academic_year(params.get("academic_year"))
    base = _routes_base_queryset(memberships, actor, year)
    route = base.filter(pk=uid).first()
    if route is None:
        raise NotFound("Bus route not found.")

    is_staff = _is_staff_reader(memberships)
    assignments_qs = (
        StudentBusAssignment.objects.filter(route=route, academic_year=year)
        .select_related(
            "student__current_classroom",
            "route__campus",
            "stop",
            "academic_year",
            "over_capacity_approved_by",
        )
        .order_by("stop__order", "student__full_name")
    )

    if is_staff:
        assignments = list(assignments_qs)
        stop_counts = {}
        for row in assignments:
            stop_counts[row.stop_id] = stop_counts.get(row.stop_id, 0) + 1
        data = route_payload(
            route,
            assigned_count=len(assignments),
            include_stops=False,
            include_counts=True,
        )
        data["stops"] = [
            stop_payload(stop, rider_count=stop_counts.get(stop.pk, 0))
            for stop in route.stops.all()
        ]
        data["assignments"] = [assignment_payload(row) for row in assignments]
        data["academic_year"] = academic_year_meta(year)
        return data

    # Portal roles: return stops and only the actor's own / linked children's assignments.
    allowed_student_ids = _portal_student_ids(memberships, actor)
    own_assignments = [
        assignment_payload(row)
        for row in assignments_qs.filter(student_id__in=allowed_student_ids)
    ]
    data = route_payload(
        route,
        include_stops=True,
        include_counts=False,
    )
    data["assignments"] = own_assignments
    data["academic_year"] = academic_year_meta(year)
    return data


def _validate_stops_payload(raw_stops):
    if not isinstance(raw_stops, list) or not raw_stops:
        _invalid("stops", "Add at least one bus stop to the route.")
    cleaned = []
    seen_ids = set()
    for idx, item in enumerate(raw_stops, start=1):
        if not isinstance(item, dict):
            _invalid("stops", f"Stop #{idx} must be an object.")
        stop_id = item.get("id")
        parsed_id = None
        if stop_id not in (None, ""):
            parsed_id = _parse_uuid(stop_id, "stops")
            if parsed_id in seen_ids:
                _invalid("stops", "Duplicate stop ID in route stops.")
            seen_ids.add(parsed_id)
        stop_name = _required_text(item.get("stop_name"), "stop_name", max_length=160)
        pickup_time = _optional_time(item.get("pickup_time"), "pickup_time")
        dropoff_time = _optional_time(item.get("dropoff_time"), "dropoff_time")
        order_raw = item.get("order", idx)
        order = _positive_int(order_raw, "order", minimum=1)
        cleaned.append(
            {
                "id": parsed_id,
                "order": order,
                "stop_name": stop_name,
                "pickup_time": pickup_time,
                "dropoff_time": dropoff_time,
            }
        )
    # Normalize sequence to 1..N sorted by requested order while preserving input order on ties.
    cleaned.sort(key=lambda row: row["order"])
    for seq, item in enumerate(cleaned, start=1):
        item["order"] = seq
    return cleaned


def _sync_route_stops(route, cleaned_stops):
    existing = {stop.pk: stop for stop in route.stops.all()}
    incoming_ids = {item["id"] for item in cleaned_stops if item["id"] is not None}
    unknown_ids = incoming_ids - set(existing.keys())
    if unknown_ids:
        _invalid("stops", "One or more stop IDs do not belong to this route.")

    removed_ids = set(existing.keys()) - incoming_ids
    if removed_ids:
        blocking = (
            StudentBusAssignment.objects.filter(stop_id__in=removed_ids)
            .select_related("stop")
            .first()
        )
        if blocking is not None:
            rider_count = StudentBusAssignment.objects.filter(
                stop_id=blocking.stop_id
            ).count()
            _invalid(
                "stops",
                f"Cannot remove stop '{blocking.stop.stop_name}' because {rider_count} student assignment(s) reference it. Reassign those students first.",
            )
        BusStop.objects.filter(pk__in=removed_ids).delete()

    # Two-pass order update prevents unique constraint (route, order) collisions when reordering.
    temp_offset = 10000
    for idx, stop in enumerate(
        BusStop.objects.filter(route=route).order_by("order"), start=1
    ):
        stop.order = temp_offset + idx
        stop.save(update_fields=["order"])

    for item in cleaned_stops:
        if item["id"] is not None:
            stop = existing[item["id"]]
            stop.order = item["order"]
            stop.stop_name = item["stop_name"]
            stop.pickup_time = item["pickup_time"]
            stop.dropoff_time = item["dropoff_time"]
            stop.save()
        else:
            BusStop.objects.create(
                route=route,
                order=item["order"],
                stop_name=item["stop_name"],
                pickup_time=item["pickup_time"],
                dropoff_time=item["dropoff_time"],
            )


def _resolve_campus(raw_campus_id, memberships):
    uid = _parse_uuid(raw_campus_id, "campus_id")
    campus = Campus.objects.filter(pk=uid).first()
    if campus is None:
        _invalid("campus_id", "Campus not found.")
    _assert_write(memberships, campus.pk)
    return campus


@transaction.atomic
def create_route(payload, memberships, actor):
    _assert_write(memberships)
    campus = _resolve_campus(payload.get("campus_id"), memberships)
    code = _required_text(payload.get("code"), "code", max_length=32).upper()
    name = _required_text(payload.get("name"), "name", max_length=160)
    vehicle_plate = _required_text(
        payload.get("vehicle_plate"), "vehicle_plate", max_length=40
    ).upper()
    seat_capacity = _positive_int(
        payload.get("seat_capacity"), "seat_capacity", minimum=1
    )
    driver_name = _required_text(
        payload.get("driver_name"), "driver_name", max_length=120
    )
    driver_phone = _phone(payload.get("driver_phone"), "driver_phone")
    conductor_name = _optional_text(
        payload.get("conductor_name"), "conductor_name", max_length=120
    )
    conductor_phone = _optional_phone(
        payload.get("conductor_phone"), "conductor_phone"
    )
    is_active = _bool(payload.get("is_active"), default=True)
    cleaned_stops = _validate_stops_payload(payload.get("stops"))

    if BusRoute.objects.filter(campus=campus, code__iexact=code).exists():
        _invalid("code", "A bus route with this code already exists on this campus.")

    try:
        route = BusRoute.objects.create(
            campus=campus,
            code=code,
            name=name,
            vehicle_plate=vehicle_plate,
            seat_capacity=seat_capacity,
            driver_name=driver_name,
            driver_phone=driver_phone,
            conductor_name=conductor_name,
            conductor_phone=conductor_phone,
            is_active=is_active,
        )
    except IntegrityError:
        _invalid("code", "A bus route with this code already exists on this campus.")

    for item in cleaned_stops:
        BusStop.objects.create(
            route=route,
            order=item["order"],
            stop_name=item["stop_name"],
            pickup_time=item["pickup_time"],
            dropoff_time=item["dropoff_time"],
        )

    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships, (PRINCIPAL, SUPPORT)),
        campus_id=campus.pk,
        app_scope="demo",
        module="transport",
        entity_type="BusRoute",
        entity_id=route.pk,
        action="created",
        after_json={
            "code": route.code,
            "name": route.name,
            "seat_capacity": route.seat_capacity,
            "stops_count": len(cleaned_stops),
        },
        headline=f"{_actor_name(actor)} created bus route {route.code} ({route.name})",
    )
    return get_route_detail(route.pk, {}, memberships, actor)


@transaction.atomic
def update_route(route_id, payload, memberships, actor):
    uid = _parse_uuid(route_id, "route_id")
    route = BusRoute.objects.select_related("campus").filter(pk=uid).first()
    if route is None:
        raise NotFound("Bus route not found.")
    _assert_write(memberships, route.campus_id)

    before = {
        "code": route.code,
        "name": route.name,
        "seat_capacity": route.seat_capacity,
        "is_active": route.is_active,
    }

    if "code" in payload:
        code = _required_text(payload.get("code"), "code", max_length=32).upper()
        if (
            BusRoute.objects.filter(campus=route.campus, code__iexact=code)
            .exclude(pk=route.pk)
            .exists()
        ):
            _invalid("code", "A bus route with this code already exists on this campus.")
        route.code = code
    if "name" in payload:
        route.name = _required_text(payload.get("name"), "name", max_length=160)
    if "vehicle_plate" in payload:
        route.vehicle_plate = _required_text(
            payload.get("vehicle_plate"), "vehicle_plate", max_length=40
        ).upper()
    if "seat_capacity" in payload:
        route.seat_capacity = _positive_int(
            payload.get("seat_capacity"), "seat_capacity", minimum=1
        )
    if "driver_name" in payload:
        route.driver_name = _required_text(
            payload.get("driver_name"), "driver_name", max_length=120
        )
    if "driver_phone" in payload:
        route.driver_phone = _phone(payload.get("driver_phone"), "driver_phone")
    if "conductor_name" in payload:
        route.conductor_name = _optional_text(
            payload.get("conductor_name"), "conductor_name", max_length=120
        )
    if "conductor_phone" in payload:
        route.conductor_phone = _optional_phone(
            payload.get("conductor_phone"), "conductor_phone"
        )
    if "is_active" in payload:
        route.is_active = _bool(payload.get("is_active"), default=route.is_active)

    route.save()

    if "stops" in payload:
        cleaned_stops = _validate_stops_payload(payload.get("stops"))
        _sync_route_stops(route, cleaned_stops)

    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships, (PRINCIPAL, SUPPORT)),
        campus_id=route.campus_id,
        app_scope="demo",
        module="transport",
        entity_type="BusRoute",
        entity_id=route.pk,
        action="updated",
        before_json=before,
        after_json={
            "code": route.code,
            "name": route.name,
            "seat_capacity": route.seat_capacity,
            "is_active": route.is_active,
        },
        headline=f"{_actor_name(actor)} updated bus route {route.code} ({route.name})",
    )
    return get_route_detail(route.pk, {}, memberships, actor)


@transaction.atomic
def delete_route(route_id, memberships, actor):
    uid = _parse_uuid(route_id, "route_id")
    route = BusRoute.objects.select_related("campus").filter(pk=uid).first()
    if route is None:
        raise NotFound("Bus route not found.")
    _assert_write(memberships, route.campus_id)

    if StudentBusAssignment.objects.filter(route=route).exists():
        _invalid(
            "route",
            "Cannot delete a bus route that has student assignments. Deactivate the route instead.",
        )

    code = route.code
    name = route.name
    campus_id = route.campus_id
    route.delete()
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships, (PRINCIPAL, SUPPORT)),
        campus_id=campus_id,
        app_scope="demo",
        module="transport",
        entity_type="BusRoute",
        entity_id=uid,
        action="deleted",
        before_json={"code": code, "name": name},
        headline=f"{_actor_name(actor)} deleted bus route {code} ({name})",
    )


def _portal_student_ids(memberships, actor):
    roles = _roles(memberships)
    ids = set()
    if PARENT in roles:
        ids.update(child.pk for child in _linked_students_for_parent(actor))
    if STUDENT in roles:
        student = _student_for_user(actor)
        if student is not None:
            ids.add(student.pk)
    return ids


def list_assignments_queryset(params, memberships, actor):
    _assert_read(memberships)
    year = resolve_academic_year(params.get("academic_year"))
    query = (
        StudentBusAssignment.objects.filter(academic_year=year)
        .select_related(
            "student__current_classroom",
            "route__campus",
            "stop",
            "academic_year",
            "over_capacity_approved_by",
        )
        .order_by("route__code", "stop__order", "student__full_name")
    )
    if _is_staff_reader(memberships):
        campus_ids = _campus_ids_for(memberships, STAFF_READ_ROLES)
        if campus_ids is not None:
            query = query.filter(route__campus_id__in=campus_ids)
    else:
        allowed_ids = _portal_student_ids(memberships, actor)
        if not allowed_ids:
            return StudentBusAssignment.objects.none(), year
        query = query.filter(student_id__in=allowed_ids)

    route_id = (params.get("route") or "").strip()
    if route_id:
        query = query.filter(route_id=_parse_uuid(route_id, "route"))

    student_id = (params.get("student") or "").strip()
    if student_id:
        query = query.filter(student_id=_parse_uuid(student_id, "student"))

    campus = (params.get("campus") or "").strip()
    if campus:
        query = query.filter(route__campus_id=campus)

    search = (params.get("search") or "").strip()
    if search:
        query = query.filter(
            Q(student__full_name__icontains=search)
            | Q(student__student_code__icontains=search)
            | Q(route__code__icontains=search)
            | Q(route__name__icontains=search)
            | Q(stop__stop_name__icontains=search)
        )

    return query, year


def _enforce_capacity_and_approval(route, year, *, confirm_over_capacity, memberships, actor, exclude_assignment_id=None):
    qs = StudentBusAssignment.objects.filter(route=route, academic_year=year)
    if exclude_assignment_id is not None:
        qs = qs.exclude(pk=exclude_assignment_id)
    assigned_count = qs.count()
    if assigned_count < route.seat_capacity:
        return None
    if not confirm_over_capacity:
        raise EnvelopeError(
            409,
            "route_capacity_exceeded",
            (
                f"{route.code} ({route.name}) is at seat capacity "
                f"({assigned_count}/{route.seat_capacity} riders). "
                "Principal confirmation is required to assign a student beyond capacity."
            ),
        )
    if PRINCIPAL not in _roles(memberships):
        raise EnvelopeError(
            403,
            "principal_override_required",
            "Only the Principal can confirm assigning a student beyond seat capacity.",
        )
    return actor


@transaction.atomic
def assign_student(payload, memberships, actor):
    _assert_write(memberships)
    year = resolve_academic_year(payload.get("academic_year_id"))
    _assert_editable_year(year)

    student_uid = _parse_uuid(payload.get("student_id"), "student_id")
    route_uid = _parse_uuid(payload.get("route_id"), "route_id")
    stop_uid = _parse_uuid(payload.get("stop_id"), "stop_id")

    route = (
        BusRoute.objects.select_for_update()
        .select_related("campus")
        .filter(pk=route_uid)
        .first()
    )
    if route is None:
        _invalid("route_id", "Bus route not found.")
    _assert_write(memberships, route.campus_id)

    if not route.is_active:
        _invalid("route_id", "Cannot assign students to an inactive bus route.")

    stop = BusStop.objects.filter(pk=stop_uid, route=route).first()
    if stop is None:
        _invalid("stop_id", "Selected bus stop does not belong to this route.")

    student = (
        Student.objects.select_related("campus", "current_classroom")
        .filter(pk=student_uid)
        .first()
    )
    if student is None:
        _invalid("student_id", "Student not found.")
    if student.status not in ENROLLED_STATUSES:
        _invalid(
            "student_id",
            "Only currently enrolled students can be assigned to a bus route.",
        )
    if student.campus_id != route.campus_id:
        _invalid(
            "student_id",
            "Student belongs to a different campus than the selected bus route.",
        )

    existing = (
        StudentBusAssignment.objects.select_related(
            "student__current_classroom",
            "route__campus",
            "stop",
            "academic_year",
            "over_capacity_approved_by",
        )
        .filter(student=student, academic_year=year)
        .first()
    )
    if existing is not None:
        raise EnvelopeError(
            409,
            "student_already_assigned",
            (
                f"{student.full_name} is already assigned to "
                f"{existing.route.code} ({existing.route.name}) at {existing.stop.stop_name}."
            ),
            server_record=assignment_payload(existing),
        )

    confirm_over_capacity = _bool(payload.get("confirm_over_capacity"), default=False)
    approver = _enforce_capacity_and_approval(
        route,
        year,
        confirm_over_capacity=confirm_over_capacity,
        memberships=memberships,
        actor=actor,
    )

    assignment = StudentBusAssignment.objects.create(
        student=student,
        route=route,
        stop=stop,
        academic_year=year,
        over_capacity_approved_by=approver,
    )
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships, (PRINCIPAL, SUPPORT)),
        campus_id=route.campus_id,
        app_scope="demo",
        module="transport",
        entity_type="StudentBusAssignment",
        entity_id=assignment.pk,
        action="assigned" if approver is None else "assigned_over_capacity",
        after_json={
            "student_code": student.student_code,
            "route_code": route.code,
            "stop_name": stop.stop_name,
            "academic_year": year.label,
            "over_capacity_approved": approver is not None,
        },
        headline=(
            f"{_actor_name(actor)} assigned {student.full_name} to {route.code} ({stop.stop_name})"
            + (" [over-capacity override]" if approver is not None else "")
        ),
    )
    return assignment_payload(assignment)


@transaction.atomic
def update_assignment(assignment_id, payload, memberships, actor):
    uid = _parse_uuid(assignment_id, "assignment_id")
    assignment = (
        StudentBusAssignment.objects.select_related(
            "student__current_classroom",
            "route__campus",
            "stop",
            "academic_year",
            "over_capacity_approved_by",
        )
        .filter(pk=uid)
        .first()
    )
    if assignment is None:
        raise NotFound("Bus assignment not found.")
    _assert_write(memberships, assignment.route.campus_id)
    _assert_editable_year(assignment.academic_year)

    target_route_id = (
        _parse_uuid(payload.get("route_id"), "route_id")
        if payload.get("route_id") not in (None, "")
        else assignment.route_id
    )
    target_route = (
        BusRoute.objects.select_for_update()
        .select_related("campus")
        .filter(pk=target_route_id)
        .first()
    )
    if target_route is None:
        _invalid("route_id", "Bus route not found.")
    _assert_write(memberships, target_route.campus_id)

    route_changed = target_route.pk != assignment.route_id
    if route_changed:
        if not target_route.is_active:
            _invalid("route_id", "Cannot move a student to an inactive bus route.")
        if assignment.student.campus_id != target_route.campus_id:
            _invalid(
                "route_id",
                "Student belongs to a different campus than the selected bus route.",
            )

    target_stop_id = (
        _parse_uuid(payload.get("stop_id"), "stop_id")
        if payload.get("stop_id") not in (None, "")
        else assignment.stop_id
    )
    target_stop = BusStop.objects.filter(pk=target_stop_id, route=target_route).first()
    if target_stop is None:
        _invalid("stop_id", "Selected bus stop does not belong to the selected route.")

    before = {
        "route_code": assignment.route.code,
        "stop_name": assignment.stop.stop_name,
    }
    approver = assignment.over_capacity_approved_by
    if route_changed:
        confirm_over_capacity = _bool(
            payload.get("confirm_over_capacity"), default=False
        )
        approver = _enforce_capacity_and_approval(
            target_route,
            assignment.academic_year,
            confirm_over_capacity=confirm_over_capacity,
            memberships=memberships,
            actor=actor,
            exclude_assignment_id=assignment.pk,
        )

    assignment.route = target_route
    assignment.stop = target_stop
    assignment.over_capacity_approved_by = approver
    assignment.save()

    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships, (PRINCIPAL, SUPPORT)),
        campus_id=target_route.campus_id,
        app_scope="demo",
        module="transport",
        entity_type="StudentBusAssignment",
        entity_id=assignment.pk,
        action="reassigned" if route_changed else "updated_stop",
        before_json=before,
        after_json={
            "route_code": target_route.code,
            "stop_name": target_stop.stop_name,
            "over_capacity_approved": approver is not None,
        },
        headline=(
            f"{_actor_name(actor)} moved {assignment.student.full_name} to {target_route.code} ({target_stop.stop_name})"
            if route_changed
            else f"{_actor_name(actor)} updated {assignment.student.full_name}'s stop on {target_route.code} to {target_stop.stop_name}"
        ),
    )
    return assignment_payload(assignment)


@transaction.atomic
def remove_assignment(assignment_id, memberships, actor):
    uid = _parse_uuid(assignment_id, "assignment_id")
    assignment = (
        StudentBusAssignment.objects.select_related("student", "route", "stop", "academic_year")
        .filter(pk=uid)
        .first()
    )
    if assignment is None:
        raise NotFound("Bus assignment not found.")
    _assert_write(memberships, assignment.route.campus_id)
    _assert_editable_year(assignment.academic_year)

    student = assignment.student
    route = assignment.route
    stop = assignment.stop
    assignment.delete()
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships, (PRINCIPAL, SUPPORT)),
        campus_id=route.campus_id,
        app_scope="demo",
        module="transport",
        entity_type="StudentBusAssignment",
        entity_id=uid,
        action="removed",
        before_json={
            "student_code": student.student_code,
            "route_code": route.code,
            "stop_name": stop.stop_name,
        },
        headline=f"{_actor_name(actor)} removed {student.full_name} from bus route {route.code}",
    )


def release_student_current_bus_assignment(
    student, *, reason, actor=None, memberships=None
):
    year = current_academic_year()
    if year is None:
        return 0
    assignment = (
        StudentBusAssignment.objects.select_related("route", "stop")
        .filter(student=student, academic_year=year)
        .first()
    )
    if assignment is None:
        return 0
    route = assignment.route
    stop = assignment.stop
    assignment_id = assignment.pk
    assignment.delete()
    write_audit_event(
        actor=actor,
        actor_name=_actor_name(actor),
        role=_actor_role(memberships or [], (PRINCIPAL, SUPPORT, REGISTRAR)),
        campus_id=route.campus_id,
        app_scope="demo",
        module="transport",
        entity_type="StudentBusAssignment",
        entity_id=assignment_id,
        action="released",
        before_json={
            "student_code": student.student_code,
            "route_code": route.code,
            "stop_name": stop.stop_name,
            "reason": reason,
        },
        headline=(
            f"Released {student.full_name} from bus route {route.code} ({reason})"
        ),
    )
    return 1
