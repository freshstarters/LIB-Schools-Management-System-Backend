"""Senior-high department catalog endpoints."""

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
from demo.service import department_service as departments

READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
        BUSINESS_MANAGER,
        TEACHER,
        SUPPORT,
        PARENT,
        STUDENT,
    }
)
CREATE_ROLES = frozenset({PRINCIPAL})
UPDATE_ROLES = frozenset({PRINCIPAL, VP_ADMINISTRATION})


class _DepartmentsView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = UPDATE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class DepartmentListView(_DepartmentsView):
    write_roles = CREATE_ROLES

    def get(self, request):
        return Response(departments.list_departments())

    def post(self, request):
        def produce():
            return Response(departments.create_department(request.data), status=201)

        return run_idempotent(self, request, produce)


class DepartmentDetailView(_DepartmentsView):
    def patch(self, request, department_id):
        def produce():
            row = departments.get_department(department_id)
            if row is None:
                raise NotFound()
            enforce_unmatched_since(request, row, departments.department_payload(row))
            return Response(departments.update_department(row, request.data))

        return run_idempotent(self, request, produce)

    def delete(self, request, department_id):
        def produce():
            if not {row.role for row in request.memberships}.intersection(CREATE_ROLES):
                raise PermissionDenied()
            row = departments.get_department(department_id)
            if row is None:
                raise NotFound()
            departments.delete_department(row)
            return Response(status=204)

        return run_idempotent(self, request, produce)
