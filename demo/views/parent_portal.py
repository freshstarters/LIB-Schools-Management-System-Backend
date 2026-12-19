"""Parent/Guardian self-service portal endpoints."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.pagination import DefaultPagination
from core.helpers.permissions import PARENT, HasSchoolRole
from core.service.auth import user_from_bearer
from demo.service import communications_service as comms
from demo.service import parent_portal_service as portal


class _ParentPortalView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = frozenset({PARENT})
    write_roles = frozenset({PARENT})

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class ParentPortalChildrenView(_ParentPortalView):
    def get(self, request):
        return Response(
            portal.list_portal_children(request.memberships, request.school_user)
        )


class ParentPortalChildOverviewView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_overview(student_id, request.memberships, request.school_user)
        )


class ParentPortalChildAttendanceView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_attendance(
                student_id,
                request.query_params,
                request.memberships,
                request.school_user,
            )
        )


class ParentPortalChildGradesView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_grades(
                student_id,
                request.query_params,
                request.memberships,
                request.school_user,
            )
        )


class ParentPortalChildFeesView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_fees(student_id, request.memberships, request.school_user)
        )


class ParentPortalChildTimetableView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_timetable(student_id, request.memberships, request.school_user)
        )


class ParentPortalChildTransportView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_transport(student_id, request.memberships, request.school_user)
        )


class ParentPortalChildLibraryView(_ParentPortalView):
    def get(self, request, student_id):
        return Response(
            portal.get_child_library(student_id, request.memberships, request.school_user)
        )


class ParentPortalPreferencesView(_ParentPortalView):
    def get(self, request):
        return Response(
            portal.get_parent_preferences(request.memberships, request.school_user)
        )

    def patch(self, request):
        return Response(
            portal.update_parent_preferences(
                request.data,
                request.memberships,
                request.school_user,
            )
        )


class ParentPortalInquiryListView(_ParentPortalView):
    def get(self, request):
        queryset, unread_count = comms.list_inquiries(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [comms.inquiry_payload(row) for row in page]
        response = paginator.get_paginated_response(rows)
        response.data = {**response.data, "unread_count": unread_count}
        return response

    def post(self, request):
        def produce():
            return Response(
                comms.create_inquiry(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class ParentPortalInquiryDetailView(_ParentPortalView):
    def get(self, request, inquiry_id):
        return Response(
            comms.get_inquiry_detail(
                inquiry_id,
                request.memberships,
                request.school_user,
            )
        )


class ParentPortalInquiryReplyView(_ParentPortalView):
    def post(self, request, inquiry_id):
        def produce():
            return Response(
                comms.add_inquiry_reply(
                    inquiry_id,
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)
