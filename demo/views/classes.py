"""Classrooms, subjects, weekly timetable, absences, and substitutions."""

from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import enforce_unmatched_since, run_idempotent
from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    SUPPORT,
    TEACHER,
    VP_ADMINISTRATION,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.models import Classroom, TimetableSlot
from demo.service import class_service
from demo.service import timetable_service as timetable
from demo.service.timetable_service import monrovia_today
from django.utils.dateparse import parse_date

READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
        BUSINESS_MANAGER,
        TEACHER,
        PARENT,
        STUDENT,
    }
)
WRITE_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION})
SESSION_WRITE_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION, VP_ADMINISTRATION})
ADMIN_SESSION_FIELDS = frozenset({"session", "department_id"})


class _AcademicsView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class SubjectListView(_AcademicsView):
    read_roles = READ_ROLES | frozenset({SUPPORT})
    write_roles = frozenset()

    def get(self, request):
        return Response(class_service.list_subjects())


class TeacherOptionListView(_AcademicsView):
    write_roles = frozenset()

    def get(self, request):
        campus_id = request.query_params.get("campus") or None
        return Response(class_service.teacher_options(campus_id))


class ClassroomListView(_AcademicsView):
    write_roles = WRITE_ROLES

    def get(self, request):
        return Response(class_service.list_classrooms(request.memberships))

    def post(self, request):
        def produce():
            return Response(class_service.create_classroom(request.data), status=201)

        return run_idempotent(self, request, produce)


class ClassroomDetailView(_AcademicsView):
    write_roles = SESSION_WRITE_ROLES

    def get(self, request, classroom_id):
        body = class_service.get_classroom(request.memberships, classroom_id)
        if body is None:
            raise NotFound()
        return Response(body)

    def patch(self, request, classroom_id):
        def produce():
            classroom = _writable_classroom(request, classroom_id)
            roles = {row.role for row in request.memberships}
            if VP_ADMINISTRATION in roles and not roles.intersection(WRITE_ROLES):
                extra = set(request.data) - ADMIN_SESSION_FIELDS
                if extra:
                    raise PermissionDenied()
            enforce_unmatched_since(request, classroom, timetable.classroom_payload(classroom))
            return Response(class_service.update_classroom(classroom, request.data))

        return run_idempotent(self, request, produce)

    def delete(self, request, classroom_id):
        def produce():
            if not {row.role for row in request.memberships}.intersection(WRITE_ROLES):
                raise PermissionDenied()
            classroom = _writable_classroom(request, classroom_id)
            class_service.delete_classroom(classroom)
            return Response(status=204)

        return run_idempotent(self, request, produce)


class ClassroomSubjectsView(_AcademicsView):
    def get(self, request, classroom_id):
        body = class_service.get_classroom(request.memberships, classroom_id)
        if body is None:
            raise NotFound()
        return Response(body["subjects"])

    def put(self, request, classroom_id):
        def produce():
            classroom = _writable_classroom(request, classroom_id)
            if not {row.role for row in request.memberships}.intersection(WRITE_ROLES):
                raise PermissionDenied()
            return Response(class_service.replace_subjects(classroom, request.data))

        return run_idempotent(self, request, produce)


class TimetableListView(_AcademicsView):
    def get(self, request):
        classroom_id = request.query_params.get("classroom") or None
        teacher_id = request.query_params.get("teacher") or None
        slots = timetable.slots_for_actor(
            request.memberships,
            classroom_id=classroom_id,
            teacher_id=teacher_id,
        )
        return Response([timetable.slot_payload(row) for row in slots])

    def post(self, request):
        def produce():
            return Response(timetable.create_slot(request.data), status=201)

        return run_idempotent(self, request, produce)


class TimetableDetailView(_AcademicsView):
    def patch(self, request, slot_id):
        def produce():
            slot = _writable_slot(request, slot_id)
            enforce_unmatched_since(request, slot, timetable.slot_payload(slot))
            return Response(timetable.update_slot(slot, request.data))

        return run_idempotent(self, request, produce)

    def delete(self, request, slot_id):
        def produce():
            slot = _writable_slot(request, slot_id)
            timetable.delete_slot(slot)
            return Response(status=204)

        return run_idempotent(self, request, produce)


class UncoveredTimetableView(_AcademicsView):
    write_roles = frozenset()

    def get(self, request):
        raw = request.query_params.get("date")
        day = monrovia_today() if raw in (None, "") else parse_date(raw)
        if day is None:
            return Response({"date": ["Enter a valid date."]}, status=400)
        rows, count = timetable.uncovered_slots(request.memberships, day)
        return Response({"count": count, "results": rows})


class AbsenceView(_AcademicsView):
    def post(self, request):
        def produce():
            return Response(
                timetable.upsert_absence(request.data, request.memberships),
                status=201,
            )

        return run_idempotent(self, request, produce)

    def delete(self, request):
        def produce():
            raw_date = request.query_params.get("date")
            day = None if raw_date in (None, "") else parse_date(raw_date)
            if raw_date not in (None, "") and day is None:
                return Response({"date": ["Enter a valid date."]}, status=400)
            timetable.delete_absence(
                memberships=request.memberships,
                absence_id=request.query_params.get("id") or None,
                teacher_id=request.query_params.get("teacher_id") or None,
                on_date=day,
            )
            return Response(status=204)

        return run_idempotent(self, request, produce)


class SubstitutionListView(_AcademicsView):
    def get(self, request):
        date_raw = request.query_params.get("date")
        day = None if date_raw in (None, "") else parse_date(date_raw)
        if date_raw not in (None, "") and day is None:
            return Response({"date": ["Enter a valid date."]}, status=400)
        return Response(timetable.list_substitutions(request.memberships, on_date=day))

    def post(self, request):
        def produce():
            return Response(
                timetable.create_substitution(request.data, request.memberships),
                status=201,
            )

        return run_idempotent(self, request, produce)


def _writable_classroom(request, classroom_id):
    if not {row.role for row in request.memberships}.intersection(SESSION_WRITE_ROLES):
        raise PermissionDenied()
    classroom = (
        Classroom.objects.select_related(
            "campus",
            "academic_year",
            "grade_level__division",
            "department",
            "homeroom_teacher",
        )
        .filter(pk=classroom_id)
        .first()
    )
    if classroom is None:
        raise NotFound()
    return classroom


def _writable_slot(request, slot_id):
    if not {row.role for row in request.memberships}.intersection(WRITE_ROLES):
        raise PermissionDenied()
    slot = (
        TimetableSlot.objects.select_related(
            "classroom__campus",
            "classroom__grade_level",
            "classroom__department",
            "subject",
            "teacher",
        )
        .filter(pk=slot_id)
        .first()
    )
    if slot is None:
        raise NotFound()
    return slot
