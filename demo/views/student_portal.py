"""Student self-service portal endpoint."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.permissions import STUDENT, HasSchoolRole
from demo.service import student_portal_service as portal


class _StudentPortalView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = frozenset({STUDENT})
    write_roles = frozenset()


class StudentPortalMeView(_StudentPortalView):
    def get(self, request):
        return Response(
            portal.get_student_portal_me(request.memberships, request.school_user)
        )
