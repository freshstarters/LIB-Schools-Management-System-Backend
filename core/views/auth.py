"""Auth endpoints shared by Gojo, a core school, and the platform."""

import logging

from django.conf import settings
from django.http import HttpResponse
from django.middleware.csrf import CsrfViewMiddleware, RejectRequest, get_token
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import highest_role
from core.integrations.google_oauth import (
    GoogleSignInUnavailable,
    google_credentials_present,
)
from core.service.audit_service import mask_identifier, write_audit_event
from core.service.auth import (
    DOOR_DEMO,
    REFRESH_SECONDS,
    TENANT_MISMATCH,
    access_payload,
    authenticate_google,
    authenticate_password,
    cookie_for_door,
    cookie_name_for,
    cookie_path_for,
    public_config,
    public_user,
    resolve_door,
    revoke_browser_session,
    revoke_presented,
    rotate_session,
    sessions_from_cookies,
    start_session,
    user_from_bearer,
)
from core.tenancy.middleware import slug_from_host

logger = logging.getLogger(__name__)


class _DoorView(APIView):
    authentication_classes = []
    permission_classes = []
    door = DOOR_DEMO

    def _school(self, request):
        return resolve_door(self.door, request)


class LoginView(_DoorView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_login"

    def post(self, request):
        enforce_csrf(request)
        school = self._school(request)
        login, password = _login_body(request.data)
        scope = "demo" if self.door == DOOR_DEMO else "core"
        try:
            user = authenticate_password(self.door, login, password, school)
        except EnvelopeError:
            write_audit_event(
                actor=None,
                actor_name=mask_identifier(login),
                role="",
                app_scope=scope,
                module="auth",
                entity_type="User",
                entity_id="",
                action="login_failed",
                after_json={
                    "identifier": mask_identifier(login),
                    "method": "password",
                    "reason": "invalid_credentials",
                    "school_slug": school.slug if school else "",
                },
                headline=f"Failed sign-in attempt for {mask_identifier(login)}",
                request=request,
            )
            raise
        role = highest_role(user)
        write_audit_event(
            actor=user,
            role=role,
            app_scope=user.app_scope or scope,
            module="auth",
            entity_type="User",
            entity_id=user.pk,
            action="login_success",
            after_json={"method": "password"},
            headline=f"{user.display_name or user.email} signed in",
            request=request,
        )
        return _session_response(user, *start_session(user))


class GoogleView(_DoorView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_login"

    def initial(self, request, *args, **kwargs):
        if not google_credentials_present():
            raise EnvelopeError(
                503,
                "service_unavailable",
                "Google sign-in is not configured.",
            )
        super().initial(request, *args, **kwargs)

    def post(self, request):
        enforce_csrf(request)
        school = self._school(request)
        token = request.data.get("id_token", "")
        if not isinstance(token, str) or not token.strip():
            raise ValidationError({"id_token": ["Enter a Google ID token."]})
        scope = "demo" if self.door == DOOR_DEMO else "core"
        try:
            user = authenticate_google(self.door, token, school)
        except GoogleSignInUnavailable:
            raise EnvelopeError(
                503,
                "service_unavailable",
                "Google sign-in is not configured.",
            ) from None
        except EnvelopeError:
            write_audit_event(
                actor=None,
                actor_name="Google Sign-In",
                role="",
                app_scope=scope,
                module="auth",
                entity_type="User",
                entity_id="",
                action="login_failed",
                after_json={
                    "method": "google",
                    "reason": "invalid_or_unmatched_token",
                    "school_slug": school.slug if school else "",
                },
                headline="Failed Google sign-in attempt",
                request=request,
            )
            raise
        role = highest_role(user)
        write_audit_event(
            actor=user,
            role=role,
            app_scope=user.app_scope or scope,
            module="auth",
            entity_type="User",
            entity_id=user.pk,
            action="login_success",
            after_json={"method": "google"},
            headline=f"{user.display_name or user.email} signed in via Google",
            request=request,
        )
        return _session_response(user, *start_session(user))


class RefreshView(_DoorView):
    def post(self, request):
        enforce_csrf(request)
        school = self._school(request)
        name, _path = cookie_for_door(self.door, school)
        access, raw, user = rotate_session(
            self.door,
            request.COOKIES.get(name, ""),
            school,
        )
        return _session_response(user, access, raw)


class LogoutView(_DoorView):
    def post(self, request):
        enforce_csrf(request)
        school = self._school(request)
        name, path = cookie_for_door(self.door, school)
        user = revoke_presented(request.COOKIES.get(name, ""))
        if user is not None:
            scope = user.app_scope or ("demo" if self.door == DOOR_DEMO else "core")
            write_audit_event(
                actor=user,
                role=highest_role(user),
                app_scope=scope,
                module="auth",
                entity_type="User",
                entity_id=user.pk,
                action="logout",
                headline=f"{user.display_name or user.email} signed out",
                request=request,
            )
        response = Response(status=204)
        _clear_refresh_cookie(response, name, path)
        return response


class MeView(_DoorView):
    def get(self, request):
        expected = "demo" if self.door == DOOR_DEMO else "core"
        user = user_from_bearer(request, expected)
        if expected == "core":
            header = request.headers.get("X-Tenant-Slug", "").strip().lower()
            if header and header != (user.school.slug if user.school_id else ""):
                write_audit_event(
                    actor=user,
                    role=highest_role(user),
                    app_scope="core",
                    module="security",
                    entity_type="User",
                    entity_id=user.pk,
                    action="tenant_mismatch",
                    after_json={
                        "path": request.path,
                        "header_slug": header,
                        "token_slug": user.school.slug if user.school_id else "",
                    },
                    headline="Rejected tenant header mismatch",
                    request=request,
                )
                raise EnvelopeError(403, "tenant_mismatch", TENANT_MISMATCH)
            _reject_subdomain_mismatch(request, user)
        return Response({"user": public_user(user)})


class PasswordChangeView(_DoorView):
    def post(self, request):
        enforce_csrf(request)
        expected = "demo" if self.door == DOOR_DEMO else "core"
        user = user_from_bearer(request, expected)
        from core.service.accounts import change_own_password

        change_own_password(
            user=user,
            current_password=request.data.get("current_password"),
            new_password=request.data.get("new_password"),
        )
        write_audit_event(
            actor=user,
            role=highest_role(user),
            app_scope=user.app_scope or expected,
            module="auth",
            entity_type="User",
            entity_id=user.pk,
            action="password_change",
            headline=f"{user.display_name or user.email} changed their password",
            request=request,
        )
        return Response({"user": public_user(user)})


class AccountPasswordResetView(_DoorView):
    def post(self, request, user_id):
        enforce_csrf(request)
        expected = "demo" if self.door == DOOR_DEMO else "core"
        actor = user_from_bearer(request, expected)
        school = self._school(request)
        from core.models import User
        from core.service.accounts import set_office_password, staff_send_reset_link
        from core.service.auth import _door_matches

        target = User.objects.filter(pk=user_id).first()
        if target is None or not _door_matches(self.door, target, school):
            raise EnvelopeError(404, "not_found", "Account not found.")
        mode = request.data.get("mode") or "password"
        if mode == "link":
            result = staff_send_reset_link(
                actor=actor,
                target=target,
                door=self.door,
                school=school,
            )
            write_audit_event(
                actor=actor,
                role=highest_role(actor),
                app_scope=expected,
                module="auth",
                entity_type="User",
                entity_id=target.pk,
                action="password_reset_link_sent",
                after_json={"mode": "link"},
                headline=f"{actor.display_name or actor.email} sent password reset link to {target.display_name or target.email}",
                request=request,
            )
            return Response(result)
        set_office_password(
            actor=actor,
            target=target,
            password=request.data.get("password"),
            login_alias=request.data.get("username"),
        )
        write_audit_event(
            actor=actor,
            role=highest_role(actor),
            app_scope=expected,
            module="auth",
            entity_type="User",
            entity_id=target.pk,
            action="password_reset",
            after_json={"mode": "office_password"},
            headline=f"{actor.display_name or actor.email} reset password for {target.display_name or target.email}",
            request=request,
        )
        return Response({"user": public_user(target)})


class ConfigView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        django_request = getattr(request, "_request", request)
        return Response(public_config(get_token(django_request)))


class SessionsView(_DoorView):
    def get(self, request):
        door = DOOR_DEMO if self.door == DOOR_DEMO else "core"
        return Response({"sessions": sessions_from_cookies(request.COOKIES, door)})


class SessionDetailView(_DoorView):
    def delete(self, request, session_id):
        enforce_csrf(request)
        door = DOOR_DEMO if self.door == DOOR_DEMO else "core"
        name, path = revoke_browser_session(request.COOKIES, door, session_id)
        response = Response(status=204)
        _clear_refresh_cookie(response, name, path)
        return response


def _reject_subdomain_mismatch(request, user):
    if settings.TENANCY_ROUTING_MODE != "subdomain":
        return
    host_slug = slug_from_host(request.get_host(), settings.TENANCY_BASE_DOMAIN)
    if user.school_id:
        matches = host_slug == user.school.slug
    else:
        matches = host_slug == "platform"
    if matches:
        return
    logger.warning("tenant jwt mismatch path=%s slug=%s", request.path, host_slug or "")
    write_audit_event(
        actor=user,
        role="",
        app_scope="core",
        module="security",
        entity_type="User",
        entity_id=user.pk,
        action="tenant_mismatch",
        after_json={
            "path": request.path,
            "host_slug": host_slug or "",
            "token_slug": user.school.slug if user.school_id else "",
        },
        headline="Rejected subdomain tenant mismatch",
        request=request,
    )
    raise EnvelopeError(403, "tenant_mismatch", TENANT_MISMATCH)


def enforce_csrf(request):
    django_request = getattr(request, "_request", request)
    if getattr(django_request, "_dont_enforce_csrf_checks", False):
        return
    middleware = CsrfViewMiddleware(lambda req: HttpResponse())
    try:
        middleware._check_token(django_request)
    except RejectRequest:
        raise EnvelopeError(403, "csrf_failed", "CSRF verification failed.") from None


def _login_body(data):
    login = data.get("login", "")
    password = data.get("password", "")
    errors = {}
    if not isinstance(login, str) or not login.strip():
        errors["login"] = ["Enter an email, phone, student ID, staff ID, or username."]
    if not isinstance(password, str) or password == "":
        errors["password"] = ["Enter a password."]
    if errors:
        raise ValidationError(errors)
    return login.strip(), password


def _session_response(user, access, raw):
    response = Response(access_payload(user, access))
    _set_refresh_cookie(response, cookie_name_for(user), raw, cookie_path_for(user))
    return response


def _set_refresh_cookie(response, name, value, path):
    response.set_cookie(
        name,
        value,
        max_age=REFRESH_SECONDS,
        path=path,
        secure=not settings.DEBUG,
        httponly=True,
        samesite=settings.COOKIE_SAMESITE,
    )


def _clear_refresh_cookie(response, name, path):
    response.delete_cookie(name, path=path, samesite=settings.COOKIE_SAMESITE)
