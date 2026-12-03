"""Library & Textbooks catalog, circulation loans, and PDF materials endpoints."""

from django.http import HttpResponse
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from core.helpers.idempotency import run_idempotent
from core.helpers.pagination import DefaultPagination
from core.helpers.permissions import (
    PARENT,
    PRINCIPAL,
    REGISTRAR,
    STUDENT,
    SUPPORT,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
    HasSchoolRole,
)
from core.service.auth import user_from_bearer
from demo.service import library_service as library

READ_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
        SUPPORT,
        PARENT,
        STUDENT,
    }
)
WRITE_ROLES = frozenset({PRINCIPAL, SUPPORT})
MATERIAL_WRITE_ROLES = frozenset({PRINCIPAL, SUPPORT, TEACHER})


class _LibraryView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    app_scope = "demo"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES

    def idempotency_user(self, request):
        return user_from_bearer(request, "demo")


class LibraryBookListView(_LibraryView):
    def get(self, request):
        queryset = library.list_books_queryset(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        summary = library.books_summary(request.memberships, request.school_user)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [
            library.book_payload(row, overdue_count=getattr(row, "overdue_count", 0))
            for row in page
        ]
        response = paginator.get_paginated_response(rows)
        response.data = {
            **response.data,
            "summary": summary,
        }
        return response

    def post(self, request):
        def produce():
            return Response(
                library.create_book(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class LibraryBookDetailView(_LibraryView):
    def get(self, request, book_id):
        return Response(
            library.get_book(book_id, request.memberships, request.school_user)
        )

    def patch(self, request, book_id):
        return Response(
            library.update_book(
                book_id,
                request.data,
                request.memberships,
                request.school_user,
            )
        )

    def delete(self, request, book_id):
        library.delete_book(book_id, request.memberships, request.school_user)
        return Response(status=204)


class LibraryLoanListView(_LibraryView):
    def get(self, request):
        queryset = library.list_loans_queryset(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        summary = library.loans_summary(request.memberships, request.school_user)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [library.loan_payload(row) for row in page]
        response = paginator.get_paginated_response(rows)
        response.data = {
            **response.data,
            "summary": summary,
        }
        return response

    def post(self, request):
        def produce():
            return Response(
                library.issue_loan(
                    request.data,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class LibraryLoanReturnView(_LibraryView):
    def post(self, request, loan_id):
        def produce():
            return Response(
                library.return_loan(
                    loan_id,
                    request.memberships,
                    request.school_user,
                )
            )

        return run_idempotent(self, request, produce)


class LibraryMaterialListView(_LibraryView):
    write_roles = MATERIAL_WRITE_ROLES
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        queryset = library.list_materials_queryset(
            request.query_params,
            request.memberships,
            request.school_user,
        )
        upload_options = library.upload_options_for_actor(
            request.memberships,
            request.school_user,
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = [library.material_payload(row) for row in page]
        response = paginator.get_paginated_response(rows)
        response.data = {
            **response.data,
            "upload_options": upload_options,
        }
        return response

    def post(self, request):
        def produce():
            data = request.data.dict() if hasattr(request.data, "dict") else dict(request.data)
            pdf_file = request.FILES.get("pdf_file") or request.FILES.get("file")
            return Response(
                library.upload_material(
                    data,
                    pdf_file,
                    request.memberships,
                    request.school_user,
                ),
                status=201,
            )

        return run_idempotent(self, request, produce)


class LibraryMaterialDetailView(_LibraryView):
    write_roles = MATERIAL_WRITE_ROLES

    def delete(self, request, material_id):
        library.delete_material(
            material_id,
            request.memberships,
            request.school_user,
        )
        return Response(status=204)


class LibraryMaterialFileView(_LibraryView):
    write_roles = frozenset()

    def get(self, request, material_id):
        content, filename = library.open_material_file(
            material_id,
            request.memberships,
            request.school_user,
        )
        download = str(request.query_params.get("download") or "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        disposition = "attachment" if download else "inline"
        response = HttpResponse(content, content_type="application/pdf")
        response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        return response
