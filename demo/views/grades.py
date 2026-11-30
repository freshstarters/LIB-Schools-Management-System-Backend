"""Liberian gradebook sheet and marking-period lock endpoints."""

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
from demo.service import grading_service as grading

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


class _GradesView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class GradeSheetView(_GradesView):
    def get(self, request):
        return Response(
            grading.get_sheet(request.query_params, request.memberships, actor=request.school_user)
        )

    def post(self, request):
        def produce():
            return Response(
                grading.save_sheet(
                    request.data,
                    request.memberships,
                    request.school_user,
                    unmatched_since=request.headers.get("If-Unmatched-Since"),
                ),
                status=200,
            )

        return run_idempotent(self, request, produce)


class GradeMatrixView(_GradesView):
    def get(self, request):
        return Response(
            grading.get_matrix(request.query_params, request.memberships, actor=request.school_user)
        )


class GradePeriodLockView(_GradesView):
    write_roles = LOCK_ROLES

    def post(self, request, period_id):
        def produce():
            return Response(
                grading.set_period_lock(
                    period_id,
                    request.memberships,
                    request.school_user,
                    locked=True,
                )
            )

        return run_idempotent(self, request, produce)


class GradePeriodUnlockView(_GradesView):
    write_roles = LOCK_ROLES

    def post(self, request, period_id):
        def produce():
            return Response(
                grading.set_period_lock(
                    period_id,
                    request.memberships,
                    request.school_user,
                    locked=False,
                )
            )

        return run_idempotent(self, request, produce)


class GradeSemesterLockView(_GradesView):
    write_roles = LOCK_ROLES

    def post(self, request, semester):
        def produce():
            return Response(
                grading.set_semester_lock(
                    semester,
                    request.memberships,
                    request.school_user,
                    locked=True,
                )
            )

        return run_idempotent(self, request, produce)


class GradeSemesterUnlockView(_GradesView):
    write_roles = LOCK_ROLES

    def post(self, request, semester):
        def produce():
            return Response(
                grading.set_semester_lock(
                    semester,
                    request.memberships,
                    request.school_user,
                    locked=False,
                )
            )

        return run_idempotent(self, request, produce)
