"""Announcements, SMS Wallet, Notification Logs, and Parent Inquiries endpoints."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.pagination import DefaultPagination
from core.helpers.permissions import HasSchoolRole
from core.service.auth import user_from_bearer
from demo.service import communications_service as comms


class _CommsView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = comms.ALL_SCHOOL_ROLES
    write_roles = comms.ANNOUNCEMENT_WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class AnnouncementListView(_CommsView):
    def get(self, request):
        queryset = comms.list_announcements(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        summary = comms.announcements_summary(request.memberships, request.school_user)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [comms.announcement_payload(row) for row in page]
        response = paginator.get_paginated_response(rows)
        response.data = {**response.data, "summary": summary}
        return response

    def post(self, request):
        def produce():
            return Response(
                comms.create_announcement(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class AnnouncementDetailView(_CommsView):
    def get(self, request, announcement_id):
        return Response(
            comms.get_announcement_detail(
                announcement_id,
                request.memberships,
                request.school_user,
            )
        )

    def patch(self, request, announcement_id):
        return Response(
            comms.update_announcement(
                announcement_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, announcement_id):
        comms.delete_announcement(
            announcement_id,
            request.memberships,
            request.school_user,
        )
        return Response(status=204)


class AnnouncementPublishView(_CommsView):
    def post(self, request, announcement_id):
        comms.preflight_sms_unconfigured(
            announcement_id,
            request.memberships,
            request.school_user,
        )

        def produce():
            return Response(
                comms.publish_announcement(
                    announcement_id,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)


class AnnouncementArchiveView(_CommsView):
    def post(self, request, announcement_id):
        return Response(
            comms.archive_announcement(
                announcement_id,
                request.memberships,
                request.school_user,
            )
        )


class SmsWalletView(_CommsView):
    read_roles = comms.WALLET_READ_ROLES
    write_roles = comms.WALLET_TOPUP_ROLES

    def get(self, request):
        return Response(comms.get_sms_wallet(request.memberships))

    def patch(self, request):
        return Response(
            comms.update_sms_wallet(
                request.data,
                request.memberships,
                request.school_user,
            )
        )


class SmsWalletTopUpView(_CommsView):
    read_roles = comms.WALLET_READ_ROLES
    write_roles = comms.WALLET_TOPUP_ROLES

    def post(self, request):
        def produce():
            return Response(
                comms.topup_sms_wallet(
                    request.data,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)


class NotificationLogListView(_CommsView):
    read_roles = comms.LOG_READ_ROLES
    write_roles = frozenset()

    def get(self, request):
        queryset = comms.list_notification_logs(
            request.query_params,
            request.memberships,
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [comms.notification_log_payload(row) for row in page]
        return paginator.get_paginated_response(rows)


class ParentInquiryListView(_CommsView):
    read_roles = comms.INQUIRY_STAFF_ROLES | frozenset({"parent"})
    write_roles = frozenset({"parent"})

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


class ParentInquiryDetailView(_CommsView):
    read_roles = comms.INQUIRY_STAFF_ROLES | frozenset({"parent"})
    write_roles = comms.INQUIRY_STAFF_ROLES

    def get(self, request, inquiry_id):
        return Response(
            comms.get_inquiry_detail(
                inquiry_id,
                request.memberships,
                request.school_user,
            )
        )

    def patch(self, request, inquiry_id):
        return Response(
            comms.update_inquiry(
                inquiry_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )


class ParentInquiryReplyView(_CommsView):
    read_roles = comms.INQUIRY_STAFF_ROLES | frozenset({"parent"})
    write_roles = comms.INQUIRY_STAFF_ROLES | frozenset({"parent"})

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
