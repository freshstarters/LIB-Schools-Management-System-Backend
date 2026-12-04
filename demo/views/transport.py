"""School Bus Routes, ordered stops, and student bus assignment endpoints."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.pagination import DefaultPagination
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    SUPPORT,
    TEACHER,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.service import transport_service as transport

READ_ROLES = frozenset({PRINCIPAL, REGISTRAR, TEACHER, SUPPORT, PARENT, STUDENT})
WRITE_ROLES = frozenset({PRINCIPAL, SUPPORT})


class _TransportView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class BusRouteListView(_TransportView):
    def get(self, request):
        queryset, year = transport.list_routes_queryset(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        is_staff = transport._is_staff_reader(request.memberships)
        summary = transport.routes_summary(
            request.memberships,
            request.school_user,
            year,
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [
            transport.route_payload(
                row,
                assigned_count=getattr(row, "assigned_count", 0),
                include_stops=True,
                include_counts=is_staff,
            )
            for row in page
        ]
        response = paginator.get_paginated_response(rows)
        response.data = {
            **response.data,
            "summary": summary,
            "academic_year": transport.academic_year_meta(year),
        }
        return response

    def post(self, request):
        def produce():
            return Response(
                transport.create_route(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class BusRouteDetailView(_TransportView):
    def get(self, request, route_id):
        return Response(
            transport.get_route_detail(
                route_id,
                request.query_params,
                request.memberships,
                request.school_user,
            )
        )

    def patch(self, request, route_id):
        return Response(
            transport.update_route(
                route_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, route_id):
        transport.delete_route(
            route_id,
            request.memberships,
            request.school_user,
        )
        return Response(status=204)


class StudentBusAssignmentListView(_TransportView):
    def get(self, request):
        queryset, year = transport.list_assignments_queryset(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [transport.assignment_payload(row) for row in page]
        response = paginator.get_paginated_response(rows)
        response.data = {
            **response.data,
            "academic_year": transport.academic_year_meta(year),
        }
        return response

    def post(self, request):
        def produce():
            return Response(
                transport.assign_student(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class StudentBusAssignmentDetailView(_TransportView):
    def patch(self, request, assignment_id):
        return Response(
            transport.update_assignment(
                assignment_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, assignment_id):
        transport.remove_assignment(
            assignment_id,
            request.memberships,
            request.school_user,
        )
        return Response(status=204)
