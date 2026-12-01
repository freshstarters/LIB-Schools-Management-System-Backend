"""WAEC / WASSCE & Grade 9 LJHSCE readiness tracker endpoints."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.permissions import (
    BUSINESS_MANAGER,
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
from demo.service import waec_service as waec

READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        BUSINESS_MANAGER,
        TEACHER,
        PARENT,
        STUDENT,
    }
)
WRITE_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION, BUSINESS_MANAGER})
SYNC_ROLES = frozenset({PRINCIPAL, VP_INSTRUCTION})


class _WaecView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class WaecCandidateListView(_WaecView):
    def get(self, request):
        return Response(
            waec.list_candidates(
                request.query_params,
                request.memberships,
                request.school_user,
            )
        )

    def post(self, request):
        def produce():
            return Response(
                waec.create_candidate(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class WaecCandidateDetailView(_WaecView):
    def get(self, request, candidate_id):
        return Response(
            waec.get_candidate(
                candidate_id,
                request.memberships,
                request.school_user,
            )
        )

    def patch(self, request, candidate_id):
        return Response(
            waec.update_candidate(
                candidate_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, candidate_id):
        waec.delete_candidate(
            candidate_id,
            request.memberships,
            request.school_user,
        )
        return Response(status=204)


class WaecCandidateSyncView(_WaecView):
    write_roles = SYNC_ROLES

    def post(self, request):
        def produce():
            return Response(
                waec.sync_candidates(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=200,
            )

        return run_idempotent(self, request, produce)
