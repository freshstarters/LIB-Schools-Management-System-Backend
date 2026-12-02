"""Admissions pipeline endpoints for Gojo School."""

from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.permissions import BUSINESS_MANAGER, PRINCIPAL, REGISTRAR, HasSchoolRole
from core.service.auth import user_from_bearer
from demo.service import admissions_service as admissions

READ_ROLES = frozenset({PRINCIPAL, REGISTRAR, BUSINESS_MANAGER})
WRITE_ROLES = frozenset({PRINCIPAL, REGISTRAR})


class _AdmissionsView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class AdmissionListView(_AdmissionsView):
    def get(self, request):
        return Response(admissions.list_applicants(request.query_params, request.memberships))

    def post(self, request):
        def produce():
            return Response(
                admissions.create_applicant(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class AdmissionDetailView(_AdmissionsView):
    def get(self, request, applicant_id):
        return Response(admissions.get_applicant(applicant_id, request.memberships))

    def patch(self, request, applicant_id):
        return Response(
            admissions.update_applicant(
                applicant_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, applicant_id):
        admissions.delete_applicant(
            applicant_id,
            request.memberships,
            request.school_user,
        )
        return Response(status=204)


class AdmissionStageView(_AdmissionsView):
    def post(self, request, applicant_id):
        def produce():
            return Response(
                admissions.transition_stage(
                    applicant_id,
                    request.data,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)


class AdmissionEnrollView(_AdmissionsView):
    def post(self, request, applicant_id):
        def produce():
            return Response(
                admissions.convert_applicant_to_student(
                    applicant_id,
                    request.data,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)
