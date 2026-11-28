"""Principal dashboard analytics and global search."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PRINCIPAL,
    REGISTRAR,
    SUPPORT,
    TEACHER,
    VP_ADMINISTRATION,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.service import dashboard_service as dashboard
from demo.service import search_service as search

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
    }
)


class _CampusAnalyticsView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = frozenset()

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class DashboardView(_CampusAnalyticsView):
    def get(self, request):
        actor = user_from_bearer(request, "demo")
        return Response(dashboard.build_dashboard(request.memberships, actor=actor))


class SearchView(_CampusAnalyticsView):
    def get(self, request):
        q = request.query_params.get("q") or ""
        rows = search.search(request.memberships, q)
        return Response({"results": rows, "count": len(rows)})
