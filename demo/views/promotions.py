"""Year-end promotion preview, execution, history, and academic year structure cloning views."""

from django.http import HttpResponse
from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.pagination import DefaultPagination
from core.helpers.permissions import PRINCIPAL, REGISTRAR, VP_INSTRUCTION, HasSchoolRole
from core.service.auth import user_from_bearer
from demo.service import promotion_service as promotions

PROMOTION_ROLES = frozenset({PRINCIPAL, REGISTRAR, VP_INSTRUCTION})


class _PromotionView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = PROMOTION_ROLES
    write_roles = PROMOTION_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class PromotionPreviewView(_PromotionView):
    def get(self, request):
        return Response(promotions.preview_promotions(request.query_params, request.memberships))


class PromotionExecuteView(_PromotionView):
    def post(self, request):
        def produce():
            return Response(
                promotions.execute_promotions(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=200,
            )

        return run_idempotent(self, request, produce)


class PromotionDecisionListView(_PromotionView):
    write_roles = frozenset()

    def get(self, request):
        queryset = promotions.filtered_promotion_decisions(request.query_params, request.memberships)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [promotions.promotion_decision_payload(row) for row in page]
        return paginator.get_paginated_response(rows)


class PromotionDecisionCsvView(_PromotionView):
    write_roles = frozenset()

    def get(self, request):
        content = promotions.export_promotion_decisions_csv(request.query_params, request.memberships)
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="promotion-decisions.csv"'
        return response


class AcademicYearCloneStructureView(_PromotionView):
    def post(self, request, year_id):
        def produce():
            source_year_id = (
                request.data.get("source_academic_year_id")
                if isinstance(request.data, dict)
                else None
            )
            return Response(
                promotions.clone_academic_year_structure(
                    year_id,
                    source_year_id=source_year_id,
                    actor=request.school_user,
                    memberships=request.memberships,
                ),
                status=200,
            )

        return run_idempotent(self, request, produce)


class PromotionDecisionListView(_PromotionView):
    write_roles = frozenset()

    def get(self, request):
        queryset = promotions.filtered_promotion_decisions(request.query_params, request.memberships)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [promotions.promotion_decision_payload(row) for row in page]
        return paginator.get_paginated_response(rows)


class PromotionDecisionCsvView(_PromotionView):
    write_roles = frozenset()

    def get(self, request):
        content = promotions.export_promotion_decisions_csv(request.query_params, request.memberships)
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="promotion-decisions.csv"'
        return response
