"""Report card PDF, Senior High transcript PDF, grade sheet CSV/PDF, and bulk ZIP endpoints."""

from django.http import HttpResponse
from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.service import report_service as reports

READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        PARENT,
        STUDENT,
    }
)
BULK_WRITE_ROLES = frozenset(
    {PRINCIPAL, REGISTRAR, VP_INSTRUCTION, VP_STUDENT_AFFAIRS, TEACHER}
)


class _ReportsView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = BULK_WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class StudentReportCardPdfView(_ReportsView):
    def get(self, request, student_id):
        pdf_bytes, filename = reports.build_student_report_card_pdf(
            student_id,
            request.query_params,
            request.memberships,
            request.school_user,
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class StudentTranscriptPdfView(_ReportsView):
    def get(self, request, student_id):
        pdf_bytes, filename = reports.build_student_transcript_pdf(
            student_id,
            request.memberships,
            request.school_user,
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class ClassGradeSheetCsvView(_ReportsView):
    def get(self, request, classroom_id):
        csv_bytes, filename = reports.build_class_grade_sheet_csv(
            classroom_id,
            request.query_params,
            request.memberships,
            request.school_user,
        )
        response = HttpResponse(csv_bytes, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class ClassGradeSheetPdfView(_ReportsView):
    def get(self, request, classroom_id):
        pdf_bytes, filename = reports.build_class_grade_sheet_pdf(
            classroom_id,
            request.query_params,
            request.memberships,
            request.school_user,
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class BulkClassReportCardsView(_ReportsView):
    def post(self, request, classroom_id):
        def produce():
            return Response(
                reports.start_bulk_report_cards_job(
                    classroom_id,
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=202,
            )

        return run_idempotent(self, request, produce)


class ReportExportJobListView(_ReportsView):
    read_roles = BULK_WRITE_ROLES

    def get(self, request):
        return Response(
            reports.list_report_jobs(request.query_params, request.memberships)
        )


class ReportExportJobDetailView(_ReportsView):
    read_roles = BULK_WRITE_ROLES

    def get(self, request, job_id):
        return Response(
            reports.get_report_job_status(job_id, request.memberships)
        )
