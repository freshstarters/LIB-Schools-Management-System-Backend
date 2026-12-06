"""Fail-closed AI Assist status and completion endpoint."""

from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.helpers.permissions import HasSchoolRole
from demo.service import ai_context_service as ai_service


class AiUserRateThrottle(ScopedRateThrottle):
    """Per-user throttle that keys on school_user even with custom bearer auth."""

    def allow_request(self, request, view):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        return super().allow_request(request, view)

    def get_cache_key(self, request, view):
        user = getattr(request, "school_user", None)
        if user is not None and getattr(user, "pk", None) is not None:
            ident = f"user-{user.pk}"
        else:
            ident = self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class AiAssistView(APIView):
    authentication_classes = []
    permission_classes = [HasSchoolRole]
    throttle_classes = [AiUserRateThrottle]
    throttle_scope = "ai_assist"
    app_scope = "demo"
    read_roles = ai_service.AI_ASSIST_ROLES
    write_roles = ai_service.AI_ASSIST_ROLES

    def get(self, request):
        return Response(ai_service.ai_status_payload(request.memberships))

    def post(self, request):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        ip_address = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")
        payload = ai_service.run_ai_assist(
            request.memberships,
            request.school_user,
            request.data,
            ip_address=ip_address,
        )
        return Response(payload)
