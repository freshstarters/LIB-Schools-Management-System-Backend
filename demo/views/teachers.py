"""Teachers and staff directory endpoints."""

from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import enforce_unmatched_since, run_idempotent
from core.helpers.pagination import DefaultPagination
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
from demo.service import staff_service as staff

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
CREATE_ROLES = frozenset({PRINCIPAL})
UPDATE_ROLES = frozenset({PRINCIPAL, VP_ADMINISTRATION})
STATUS_ROLES = frozenset({PRINCIPAL, VP_ADMINISTRATION})
RESET_PASSWORD_ROLES = frozenset({PRINCIPAL, VP_ADMINISTRATION})


class _TeachersView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = UPDATE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class TeacherListView(_TeachersView):
    write_roles = CREATE_ROLES

    def get(self, request):
        queryset = staff.filtered_staff(request.memberships, request.query_params)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [staff.staff_payload(row) for row in page]
        return paginator.get_paginated_response(rows)

    def post(self, request):
        def produce():
            return Response(
                staff.create_staff(
                    request.data,
                    actor=request.school_user,
                    memberships=request.memberships,
                    request=request,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class TeacherDetailView(_TeachersView):
    def get(self, request, staff_id):
        profile = _visible_staff(request, staff_id)
        return Response(staff.staff_payload(profile))

    def patch(self, request, staff_id):
        def produce():
            profile = _editable_staff(request, staff_id)
            roles = {row.role for row in request.memberships}
            if VP_ADMINISTRATION in roles and PRINCIPAL not in roles and "role" in request.data:
                raise PermissionDenied()
            enforce_unmatched_since(request, profile, staff.staff_payload(profile))
            return Response(
                staff.update_staff(
                    profile,
                    request.data,
                    actor=request.school_user,
                    memberships=request.memberships,
                    request=request,
                )
            )

        return run_idempotent(self, request, produce)


class TeacherInviteView(_TeachersView):
    write_roles = CREATE_ROLES

    def post(self, request, staff_id):
        def produce():
            profile = _principal_staff(request, staff_id)
            actor = user_from_bearer(request, "demo")
            return Response(staff.send_staff_invite(actor=actor, profile=profile))

        return run_idempotent(self, request, produce)


class TeacherAccountView(_TeachersView):
    write_roles = CREATE_ROLES

    def post(self, request, staff_id):
        def produce():
            profile = _principal_staff(request, staff_id)
            actor = user_from_bearer(request, "demo")
            return Response(
                staff.open_staff_account(
                    actor=actor,
                    profile=profile,
                    password=request.data.get("password"),
                )
            )

        return run_idempotent(self, request, produce)


class TeacherResetPasswordView(_TeachersView):
    write_roles = RESET_PASSWORD_ROLES

    def post(self, request, staff_id):
        def produce():
            profile = _editable_staff(request, staff_id)
            actor = user_from_bearer(request, "demo")
            mode = request.data.get("mode") or "password"
            return Response(
                staff.reset_staff_password(
                    actor=actor,
                    profile=profile,
                    password=request.data.get("password"),
                    mode=mode,
                )
            )

        return run_idempotent(self, request, produce)


class TeacherDeactivateView(_TeachersView):
    write_roles = STATUS_ROLES

    def post(self, request, staff_id):
        def produce():
            profile = _status_staff(request, staff_id)
            return Response(
                staff.deactivate_staff(
                    profile,
                    actor=request.school_user,
                    memberships=request.memberships,
                    request=request,
                )
            )

        return run_idempotent(self, request, produce)


class TeacherReactivateView(_TeachersView):
    write_roles = STATUS_ROLES

    def post(self, request, staff_id):
        def produce():
            profile = _status_staff(request, staff_id)
            return Response(
                staff.reactivate_staff(
                    profile,
                    actor=request.school_user,
                    memberships=request.memberships,
                    request=request,
                )
            )

        return run_idempotent(self, request, produce)


def _visible_staff(request, staff_id):
    profile = staff.get_staff(request.memberships, staff_id)
    if profile is None:
        raise NotFound()
    return profile


def _editable_staff(request, staff_id):
    if not {row.role for row in request.memberships}.intersection(UPDATE_ROLES):
        raise PermissionDenied()
    from demo.models import StaffProfile

    profile = (
        StaffProfile.objects.select_related("campus", "division", "user")
        .filter(pk=staff_id)
        .first()
    )
    if profile is None:
        raise NotFound()
    return profile


def _principal_staff(request, staff_id):
    if not {row.role for row in request.memberships}.intersection(CREATE_ROLES):
        raise PermissionDenied()
    from demo.models import StaffProfile

    profile = (
        StaffProfile.objects.select_related("campus", "division", "user")
        .filter(pk=staff_id)
        .first()
    )
    if profile is None:
        raise NotFound()
    return profile


def _status_staff(request, staff_id):
    if not {row.role for row in request.memberships}.intersection(STATUS_ROLES):
        raise PermissionDenied()
    from demo.models import StaffProfile

    profile = (
        StaffProfile.objects.select_related("campus", "division", "user")
        .filter(pk=staff_id)
        .first()
    )
    if profile is None:
        raise NotFound()
    return profile
