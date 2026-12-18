"""Daily attendance register endpoints."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.service import attendance_service as attendance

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
WRITE_ROLES = frozenset({PRINCIPAL, VP_STUDENT_AFFAIRS, TEACHER})
OFFICE_ROLES = frozenset({PRINCIPAL, VP_STUDENT_AFFAIRS})


class _AttendanceView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class AttendanceBulkView(_AttendanceView):
    def post(self, request):
        def produce():
            body = attendance.bulk_upsert(
                request.data,
                request.memberships,
                request.school_user,
                request=request,
            )
            body = attendance.finish_bulk_dispatch(body)
            return Response(body, status=200)

        return run_idempotent(self, request, produce)


class AttendanceSummaryView(_AttendanceView):
    write_roles = frozenset()

    def get(self, request):
        return Response(attendance.summary(request.query_params, request.memberships))


class AttendanceUnlockView(_AttendanceView):
    write_roles = OFFICE_ROLES

    def post(self, request, session_id):
        def produce():
            return Response(
                attendance.unlock_session(
                    session_id,
                    request.memberships,
                    actor=request.school_user,
                    request=request,
                )
            )

        return run_idempotent(self, request, produce)


class AttendanceAlertsDispatchView(_AttendanceView):
    write_roles = OFFICE_ROLES

    def post(self, request):
        def produce():
            return Response(
                attendance.dispatch_pending_alerts(request.data, request.memberships)
            )

        return run_idempotent(self, request, produce)
