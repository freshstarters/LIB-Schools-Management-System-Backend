"""Tuition, fee schedules, dual-currency LRD/USD payments, voids, and exam clearance endpoints."""

from django.http import HttpResponse
from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.service import finance_service as finance

READ_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER, REGISTRAR, PARENT})
RECEIPT_PDF_READ_ROLES = READ_ROLES | frozenset({STUDENT})
WRITE_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})


class _FinanceView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class FeeScheduleListView(_FinanceView):
    def get(self, request):
        return Response(finance.list_schedules(request.query_params, request.memberships))

    def post(self, request):
        def produce():
            return Response(
                finance.create_schedule(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class FeeScheduleDetailView(_FinanceView):
    def patch(self, request, schedule_id):
        return Response(
            finance.update_schedule(
                schedule_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, schedule_id):
        result = finance.delete_schedule(
            schedule_id,
            request.memberships,
            request.school_user,
        )
        return Response(result, status=200)


class InvoiceListView(_FinanceView):
    def get(self, request):
        return Response(
            finance.list_invoices(
                request.query_params,
                request.memberships,
                request.school_user,
            )
        )

    def post(self, request):
        def produce():
            return Response(
                finance.create_invoice(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class InvoiceDetailView(_FinanceView):
    def get(self, request, invoice_id):
        return Response(
            finance.get_invoice(
                invoice_id,
                request.memberships,
                request.school_user,
            )
        )

    def patch(self, request, invoice_id):
        return Response(
            finance.update_invoice(
                invoice_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )


class InvoiceBatchGenerateView(_FinanceView):
    def post(self, request):
        def produce():
            return Response(
                finance.generate_batch_invoices(
                    request.data,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)


class PaymentListView(_FinanceView):
    def get(self, request):
        return Response(
            finance.list_payments(
                request.query_params,
                request.memberships,
                request.school_user,
            )
        )

    def post(self, request):
        def produce():
            return Response(
                finance.record_payment(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class PaymentVoidView(_FinanceView):
    def post(self, request, receipt_id):
        def produce():
            return Response(
                finance.void_payment(
                    receipt_id,
                    request.data,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)


class ReceiptPdfView(_FinanceView):
    read_roles = RECEIPT_PDF_READ_ROLES

    def get(self, request, receipt_id):
        pdf_bytes, filename = finance.build_receipt_pdf(
            receipt_id,
            request.memberships,
            request.school_user,
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class ClearanceOverrideView(_FinanceView):
    def post(self, request):
        def produce():
            return Response(
                finance.override_exam_clearance(
                    request.data,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)
