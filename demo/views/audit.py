"""Read-only, role-scoped Audit Log endpoint for Gojo demo."""

from rest_framework.views import APIView

from core.helpers.pagination import DefaultPagination
from core.helpers.permissions import HasSchoolRole
from demo.service import audit_service as audit


class AuditLogListView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = audit.AUDIT_ROLES
    write_roles = audit.AUDIT_ROLES

    def get(self, request):
        queryset = audit.filtered_audit_events(request.memberships, request.query_params)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [audit.audit_event_payload(row) for row in page]
        response = paginator.get_paginated_response(rows)
        meta = audit.audit_filter_metadata(request.memberships)
        response.data.update(meta)
        return response
