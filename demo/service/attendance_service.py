"""Daily attendance roll call, rollups, and absence alert queueing."""

from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.idempotency import enforce_unmatched_since
from core.service.audit_service import write_audit_event
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from demo.models import (
    AbsenceAlert,
    AttendanceRecord,
    AttendanceSession,
    Classroom,
    MarkingPeriod,
    SchoolConfig,
    Student,
    StudentGuardianLink,
)

ROSTER_STATUSES = frozenset(
    {
        Student.Status.ACTIVE,
        Student.Status.HONOR_ROLL,
        Student.Status.AT_RISK,
    }
)
PRESENT_LIKE = frozenset(
    {
        AttendanceRecord.Status.PRESENT,
        AttendanceRecord.Status.LATE,
        AttendanceRecord.Status.EXCUSED,
    }
)
OFFICE_ROLES = frozenset({PRINCIPAL, VP_STUDENT_AFFAIRS})
READ_OFFICE_ROLES = frozenset({PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS})
PCT = Decimal("0.1")


def attendance_classrooms_for_actor(memberships, *, campus_id=None):
    query = Classroom.objects.select_related(
        "campus",
        "grade_level__division",
        "homeroom_teacher",
    )
    if campus_id:
        query = query.filter(campus_id=campus_id)
    roles = {row.role for row in memberships}
    if roles.intersection(READ_OFFICE_ROLES):
        return query.distinct()
    if TEACHER in roles:
        user_ids = {row.user_id for row in memberships}
        return query.filter(
            Q(homeroom_teacher_id__in=user_ids)
            | Q(subject_assignments__teacher_id__in=user_ids)
        ).distinct()
    return query.none()


def _roles(memberships):
    return {row.role for row in memberships}


def _actor_role(memberships):
    roles = _roles(memberships)
    for candidate in (PRINCIPAL, VP_STUDENT_AFFAIRS, TEACHER, REGISTRAR, VP_INSTRUCTION):
        if candidate in roles:
            return candidate
    return next(iter(roles), "")


def _assert_classroom_writer(classroom, memberships):
    roles = _roles(memberships)
    if roles.intersection(OFFICE_ROLES):
        return
    if TEACHER not in roles:
        raise PermissionDenied()
    allowed = attendance_classrooms_for_actor(memberships).filter(pk=classroom.pk)
    if not allowed.exists():
        raise PermissionDenied()


def _assert_office(memberships):
    if not _roles(memberships).intersection(OFFICE_ROLES):
        raise PermissionDenied()


def _config():
    return SchoolConfig.objects.select_related(
        "academic_year",
        "active_marking_period",
    ).first()


def _parse_uuid(raw, field):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _invalid(field, f"Enter a valid {field.replace('_', ' ')}.")


def _invalid(field, message):
    raise ValidationError({field: [message]})


def _session_date(raw):
    value = parse_date(str(raw or "").strip())
    if value is None:
        _invalid("date", "Enter a valid date.")
    return value


def _arrival(raw):
    if raw in (None, ""):
        return None
    value = parse_time(str(raw).strip())
    if value is None:
        _invalid("arrival_time", "Enter a time as HH:MM.")
    return value


def _status(raw):
    value = str(raw or "").strip()
    allowed = {choice.value for choice in AttendanceRecord.Status}
    if value not in allowed:
        _invalid("status", "Status must be Present, Late, Absent, or Excused.")
    return value


def _roster_qs(classroom):
    return Student.objects.filter(
        current_classroom=classroom,
        status__in=ROSTER_STATUSES,
    ).select_related(
        "campus",
        "current_classroom__grade_level",
    ).order_by("student_code")


def _primary_guardian(student):
    link = (
        StudentGuardianLink.objects.filter(student=student, is_primary=True)
        .select_related("guardian")
        .first()
    )
    return None if link is None else link.guardian


def _linked_student_ids(memberships):
    user_ids = {row.user_id for row in memberships if row.role == PARENT}
    if not user_ids:
        return set()
    return set(
        StudentGuardianLink.objects.filter(guardian__user_id__in=user_ids).values_list(
            "student_id",
            flat=True,
        )
    )


def _own_student_ids(memberships):
    user_ids = {row.user_id for row in memberships if row.role == STUDENT}
    if not user_ids:
        return set()
    return set(
        Student.objects.filter(user_id__in=user_ids).values_list("id", flat=True)
    )


def _visible_student_ids(memberships):
    roles = _roles(memberships)
    if roles.intersection(READ_OFFICE_ROLES | {TEACHER}):
        return None
    visible = set()
    if PARENT in roles:
        visible |= _linked_student_ids(memberships)
    if STUDENT in roles:
        visible |= _own_student_ids(memberships)
    return visible


def _percent(present_like, total):
    if total <= 0:
        return None
    value = (Decimal(present_like) * Decimal("100") / Decimal(total)).quantize(
        PCT,
        rounding=ROUND_HALF_UP,
    )
    return value


def _period_for_date(session_date, config):
    if config is None or config.academic_year_id is None:
        return None
    return (
        MarkingPeriod.objects.filter(
            academic_year_id=config.academic_year_id,
            code__in=["P1", "P2", "P3", "P4", "P5", "P6"],
            start_date__isnull=False,
            end_date__isnull=False,
            start_date__lte=session_date,
            end_date__gte=session_date,
        )
        .order_by("start_date")
        .first()
    )


def _recompute_student_caches(students, config):
    if not students:
        return
    year_id = None if config is None else config.academic_year_id
    for student in students:
        year_qs = AttendanceRecord.objects.filter(student=student)
        if year_id:
            year_qs = year_qs.filter(
                session__classroom__academic_year_id=year_id,
            )
        year_total = year_qs.count()
        year_good = year_qs.filter(status__in=PRESENT_LIKE).count()
        student.yearly_attendance_pct = _percent(year_good, year_total)

        period = None
        if config is not None:
            # Prefer period that contains the latest session date for this student.
            latest = (
                year_qs.order_by("-session__date")
                .values_list("session__date", flat=True)
                .first()
            )
            if latest is not None:
                period = _period_for_date(latest, config)
            if period is None:
                period = config.active_marking_period
        if period is not None and period.start_date and period.end_date:
            period_qs = AttendanceRecord.objects.filter(
                student=student,
                session__date__gte=period.start_date,
                session__date__lte=period.end_date,
            )
            student.attendance_pct = _percent(
                period_qs.filter(status__in=PRESENT_LIKE).count(),
                period_qs.count(),
            )
        else:
            student.attendance_pct = student.yearly_attendance_pct
        student.save(
            update_fields=[
                "attendance_pct",
                "yearly_attendance_pct",
                "updated_at",
            ]
        )


def _sync_alerts_for_record(record, previous_status):
    guardian = _primary_guardian(record.student)
    became_absent = (
        record.status == AttendanceRecord.Status.ABSENT
        and previous_status != AttendanceRecord.Status.ABSENT
    )
    left_absent = (
        previous_status == AttendanceRecord.Status.ABSENT
        and record.status != AttendanceRecord.Status.ABSENT
    )
    if left_absent:
        AbsenceAlert.objects.filter(
            record=record,
            status=AbsenceAlert.Status.PENDING,
        ).update(status=AbsenceAlert.Status.SKIPPED)
        return []

    if not became_absent or guardian is None:
        return []

    created_ids = []
    specs = []
    if guardian.sms_consent and guardian.phone:
        specs.append(AbsenceAlert.Channel.SMS)
    if guardian.email_consent and guardian.email:
        specs.append(AbsenceAlert.Channel.EMAIL)
    for channel in specs:
        existing = AbsenceAlert.objects.filter(record=record, channel=channel).first()
        if existing is not None:
            if existing.status == AbsenceAlert.Status.DISPATCHED:
                continue
            if existing.status == AbsenceAlert.Status.PENDING:
                created_ids.append(existing.pk)
                continue
            existing.status = AbsenceAlert.Status.PENDING
            existing.dispatched_at = None
            existing.guardian = guardian
            existing.save(update_fields=["status", "dispatched_at", "guardian"])
            created_ids.append(existing.pk)
            continue
        alert = AbsenceAlert.objects.create(
            record=record,
            guardian=guardian,
            channel=channel,
            status=AbsenceAlert.Status.PENDING,
        )
        created_ids.append(alert.pk)
    return created_ids


def _enqueue_dispatch(alert_ids, *, deferred_flag):
    if not alert_ids:
        return False
    try:
        from demo.tasks import dispatch_absence_alerts

        dispatch_absence_alerts.delay([str(pk) for pk in alert_ids])
        return False
    except Exception:
        deferred_flag.append(True)
        return True


@transaction.atomic
def bulk_upsert(payload, memberships, actor, *, request=None):
    classroom_id = _parse_uuid(payload.get("classroom_id"), "classroom_id")
    classroom = Classroom.objects.select_related("campus").filter(pk=classroom_id).first()
    if classroom is None:
        _invalid("classroom_id", "Classroom was not found.")
    _assert_classroom_writer(classroom, memberships)

    session_date = _session_date(payload.get("date"))
    raw_records = payload.get("records")
    if not isinstance(raw_records, list) or not raw_records:
        _invalid("records", "Include a status for every student in the class.")

    roster = list(_roster_qs(classroom))
    roster_ids = {student.pk for student in roster}
    if not roster_ids:
        _invalid("records", "This classroom has no students to mark.")

    by_student = {}
    for row in raw_records:
        if not isinstance(row, dict):
            _invalid("records", "Each record must be an object.")
        student_id = _parse_uuid(row.get("student_id"), "student_id")
        if student_id not in roster_ids:
            _invalid("student_id", "Student is not on this classroom roster.")
        if student_id in by_student:
            _invalid("student_id", "Duplicate student in the attendance batch.")
        by_student[student_id] = {
            "status": _status(row.get("status")),
            "arrival_time": _arrival(row.get("arrival_time")),
            "remark": str(row.get("remark") or "").strip()[:300],
        }

    missing = roster_ids - set(by_student)
    if missing:
        _invalid("records", "Include a status for every student in the class.")

    session, _created = AttendanceSession.objects.select_for_update().get_or_create(
        classroom=classroom,
        date=session_date,
        defaults={"taken_by": actor},
    )
    if request is not None and not _created:
        enforce_unmatched_since(
            request,
            session,
            session_payload(session, memberships=memberships),
        )
    if session.locked_at is not None:
        raise EnvelopeError(
            409,
            "attendance_locked",
            "This attendance register is locked. Unlock it before saving again.",
            server_record={"session_id": str(session.pk), "locked_at": session.locked_at.isoformat()},
        )

    existing = {
        row.student_id: row
        for row in AttendanceRecord.objects.select_for_update().filter(session=session)
    }
    had_existing = bool(existing)
    before_changes = {}
    after_changes = {}
    pending_alert_ids = []
    touched = []
    for student in roster:
        data = by_student[student.pk]
        previous = existing.get(student.pk)
        previous_status = None if previous is None else previous.status
        if previous is None:
            record = AttendanceRecord.objects.create(
                session=session,
                student=student,
                status=data["status"],
                arrival_time=data["arrival_time"],
                remark=data["remark"],
            )
        else:
            if previous.status != data["status"]:
                before_changes[student.student_code] = previous.status
                after_changes[student.student_code] = data["status"]
            previous.status = data["status"]
            previous.arrival_time = data["arrival_time"]
            previous.remark = data["remark"]
            previous.save(
                update_fields=["status", "arrival_time", "remark", "updated_at"]
            )
            record = previous
        pending_alert_ids.extend(_sync_alerts_for_record(record, previous_status))
        touched.append(student)

    now = timezone.now()
    session.taken_by = actor
    session.locked_at = now
    session.save(update_fields=["taken_by", "locked_at", "updated_at"])

    if had_existing:
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships),
            campus_id=classroom.campus_id,
            app_scope="demo",
            module="attendance",
            entity_type="AttendanceSession",
            entity_id=session.pk,
            action="attendance_edit_after_lock",
            before_json=before_changes or {"status": "re-submitted"},
            after_json=after_changes or {"locked_at": now.isoformat()},
            headline=f"Edited unlocked attendance for {classroom.display_name} ({session_date.isoformat()})",
            request=request,
        )
    else:
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships),
            campus_id=classroom.campus_id,
            app_scope="demo",
            module="attendance",
            entity_type="AttendanceSession",
            entity_id=session.pk,
            action="attendance_recorded",
            after_json={
                "classroom": classroom.display_name,
                "date": session_date.isoformat(),
                "count": len(touched),
            },
            headline=f"Recorded attendance for {classroom.display_name} ({session_date.isoformat()})",
            request=request,
        )

    config = _config()
    _recompute_student_caches(touched, config)

    trigger = (
        SchoolConfig.AbsenceAlertTrigger.AUTO
        if config is None
        else config.absence_alert_trigger
    )
    body = session_payload(session, memberships=memberships)
    body["alerts_queued"] = len(pending_alert_ids)
    body["_pending_alert_ids"] = list(pending_alert_ids)
    body["_auto_dispatch"] = trigger == SchoolConfig.AbsenceAlertTrigger.AUTO
    return body


def finish_bulk_dispatch(body):
    """Schedule Celery after commit; set deferred when the broker URL is missing."""
    pending = body.pop("_pending_alert_ids", [])
    auto = body.pop("_auto_dispatch", False)
    if not (auto and pending):
        body["alerts_dispatch_deferred"] = False
        return body
    from core.integrations.broker import resolve_broker_url

    if not resolve_broker_url():
        body["alerts_dispatch_deferred"] = True
        return body
    ids = [str(pk) for pk in pending]

    def _kick():
        from demo.tasks import dispatch_absence_alerts

        dispatch_absence_alerts.delay(ids)

    transaction.on_commit(_kick)
    body["alerts_dispatch_deferred"] = False
    return body


def unlock_session(session_id, memberships, *, actor=None, request=None):
    _assert_office(memberships)
    session = AttendanceSession.objects.select_related("classroom").filter(pk=session_id).first()
    if session is None:
        raise NotFound()
    if session.locked_at is None:
        return session_payload(session, memberships=memberships)
    prev_locked = session.locked_at.isoformat()
    session.locked_at = None
    session.save(update_fields=["locked_at", "updated_at"])
    write_audit_event(
        actor=actor,
        role=_actor_role(memberships),
        campus_id=session.classroom.campus_id,
        app_scope="demo",
        module="attendance",
        entity_type="AttendanceSession",
        entity_id=session.pk,
        action="attendance_unlock",
        before_json={"locked_at": prev_locked},
        after_json={"locked_at": None},
        headline=f"Unlocked attendance register for {session.classroom.display_name} ({session.date.isoformat()})",
        request=request,
    )
    return session_payload(session, memberships=memberships)


def dispatch_pending_alerts(payload, memberships):
    _assert_office(memberships)
    query = AbsenceAlert.objects.filter(status=AbsenceAlert.Status.PENDING)
    campus_id = payload.get("campus_id")
    date_raw = payload.get("date")
    if campus_id:
        query = query.filter(record__session__classroom__campus_id=_parse_uuid(campus_id, "campus_id"))
    if date_raw:
        query = query.filter(record__session__date=_session_date(date_raw))
    ids = list(query.values_list("id", flat=True))
    deferred = []
    if ids:
        _enqueue_dispatch(ids, deferred_flag=deferred)
        if deferred:
            # Fall back to in-process dispatch when broker is down.
            from demo.tasks import dispatch_absence_alerts

            dispatch_absence_alerts(ids)
    return {
        "dispatched_count": len(ids),
        "alerts_dispatch_deferred": bool(deferred),
    }


def summary(query_params, memberships):
    session_date = _session_date(query_params.get("date") or timezone.localdate().isoformat())
    campus_raw = query_params.get("campus") or query_params.get("campus_id")
    classroom_raw = query_params.get("classroom") or query_params.get("classroom_id")
    campus_id = _parse_uuid(campus_raw, "campus") if campus_raw else None
    classroom_id = _parse_uuid(classroom_raw, "classroom") if classroom_raw else None

    roles = _roles(memberships)
    visible_ids = _visible_student_ids(memberships)

    campus_rate = None
    locked_qs = AttendanceRecord.objects.filter(
        session__date=session_date,
        session__locked_at__isnull=False,
    )
    if campus_id:
        locked_qs = locked_qs.filter(session__classroom__campus_id=campus_id)
    if visible_ids is not None:
        locked_qs = locked_qs.filter(student_id__in=visible_ids)
    locked_total = locked_qs.count()
    if locked_total:
        campus_rate = _percent(
            locked_qs.filter(status__in=PRESENT_LIKE).count(),
            locked_total,
        )

    session = None
    records = []
    counters = {"Present": 0, "Late": 0, "Absent": 0, "Excused": 0}
    students_out = []
    locked = False
    session_id = None

    if classroom_id:
        classroom = (
            attendance_classrooms_for_actor(memberships, campus_id=campus_id)
            .filter(pk=classroom_id)
            .first()
        )
        # Parents/students: allow classroom if they have a linked/own student there.
        if classroom is None and visible_ids is not None:
            classroom = Classroom.objects.filter(
                pk=classroom_id,
                students__id__in=visible_ids,
            ).first()
        if classroom is None and roles.intersection(READ_OFFICE_ROLES | {TEACHER}):
            raise PermissionDenied()
        if classroom is None:
            raise NotFound()

        session = AttendanceSession.objects.filter(
            classroom=classroom,
            date=session_date,
        ).first()
        if session is not None:
            locked = session.locked_at is not None
            session_id = str(session.pk)

        roster = list(_roster_qs(classroom))
        if visible_ids is not None:
            roster = [row for row in roster if row.pk in visible_ids]

        by_student = {}
        if session is not None:
            by_student = {
                row.student_id: row
                for row in session.records.select_related("student").all()
            }

        for student in roster:
            record = by_student.get(student.pk)
            status = None if record is None else record.status
            if status in counters:
                counters[status] += 1
            guardian = _primary_guardian(student)
            row = {
                "student_id": str(student.pk),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "classroom_name": classroom.display_name,
                "guardian_name": None if guardian is None else guardian.full_name,
                "guardian_phone": None if guardian is None else guardian.phone,
                "status": status,
                "arrival_time": (
                    None
                    if record is None or record.arrival_time is None
                    else record.arrival_time.strftime("%H:%M")
                ),
                "remark": "" if record is None else record.remark,
                "attendance_pct": (
                    None if student.attendance_pct is None else float(student.attendance_pct)
                ),
            }
            records.append(row)
            students_out.append(row)

    pending_qs = AbsenceAlert.objects.filter(status=AbsenceAlert.Status.PENDING)
    if campus_id:
        pending_qs = pending_qs.filter(record__session__classroom__campus_id=campus_id)
    pending_qs = pending_qs.filter(record__session__date=session_date)
    pending_students = pending_qs.values("record__student_id").distinct().count()

    return {
        "date": session_date.isoformat(),
        "campus_id": None if campus_id is None else str(campus_id),
        "classroom_id": None if classroom_id is None else str(classroom_id),
        "session_id": session_id,
        "locked": locked,
        "locked_at": (
            None
            if session is None or session.locked_at is None
            else session.locked_at.isoformat()
        ),
        "campus_attendance_pct": None if campus_rate is None else float(campus_rate),
        "counters": counters,
        "pending_alert_students": pending_students,
        "records": records,
        "students": students_out,
    }


def session_payload(session, *, memberships=None):
    memberships = memberships or []
    records = []
    counters = {"Present": 0, "Late": 0, "Absent": 0, "Excused": 0}
    for record in session.records.select_related("student").all():
        if record.status in counters:
            counters[record.status] += 1
        records.append(
            {
                "student_id": str(record.student_id),
                "student_code": record.student.student_code,
                "full_name": record.student.full_name,
                "status": record.status,
                "arrival_time": (
                    None
                    if record.arrival_time is None
                    else record.arrival_time.strftime("%H:%M")
                ),
                "remark": record.remark,
            }
        )
    return {
        "id": str(session.pk),
        "session_id": str(session.pk),
        "classroom_id": str(session.classroom_id),
        "date": session.date.isoformat(),
        "taken_by_id": None if session.taken_by_id is None else str(session.taken_by_id),
        "locked": session.locked_at is not None,
        "locked_at": None if session.locked_at is None else session.locked_at.isoformat(),
        "counters": counters,
        "records": records,
        "alerts_queued": 0,
        "alerts_dispatch_deferred": False,
    }
