"""Office-opened accounts, temporary passwords, and forced password change."""

import re
import secrets
from string import ascii_letters, digits

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import actor_can_grant, actor_can_reset_password
from core.helpers.phone import InvalidLiberianPhone, normalize_liberian_phone
from core.models import InviteToken, PasswordResetToken, RoleMembership, User
from core.service.auth import (
    DOOR_DEMO,
    DOOR_PLATFORM,
    DOOR_SCHOOL,
    revoke_all_sessions,
)
from core.service.onboarding import _set_validated_password, request_password_reset

ALIAS_RE = re.compile(r"^[a-z][a-z0-9._]{2,31}$")
ID_RE = re.compile(r"^(gi|stf)-\d{4}-\d{4}$", re.IGNORECASE)
PASSWORD_ALPHABET = ascii_letters + digits + "!@#$%^&*"


def suggest_parent_username(full_name, *, door, school, exclude_user_id=None):
    """Build helena.flomo, or helena.flomo42 when that alias is taken."""
    base = _name_base(full_name)
    if len(base) < 3:
        return ""
    candidate = base[:32]
    if _alias_free(candidate, door, school, exclude_user_id=exclude_user_id):
        return candidate
    for _ in range(40):
        suffix = f"{secrets.randbelow(90) + 10}"
        trimmed = base[: max(0, 32 - len(suffix))]
        candidate = f"{trimmed}{suffix}"
        if ALIAS_RE.fullmatch(candidate) and _alias_free(
            candidate, door, school, exclude_user_id=exclude_user_id
        ):
            return candidate
    return ""


def validate_login_alias(
    value,
    *,
    door,
    school,
    exclude_user_id=None,
    allow_school_id=False,
):
    if not isinstance(value, str):
        raise ValidationError({"username": ["Enter a username."]})
    alias = value.strip().lower()
    if allow_school_id and ID_RE.fullmatch(alias):
        if not _alias_free(alias, door, school, exclude_user_id=exclude_user_id):
            raise ValidationError({"username": ["That sign-in id is already in use."]})
        return alias
    if not ALIAS_RE.fullmatch(alias):
        raise ValidationError(
            {
                "username": [
                    "Use 3–32 characters, start with a letter, "
                    "and use letters, digits, dots, or underscores."
                ]
            }
        )
    if "@" in alias or ID_RE.fullmatch(alias):
        raise ValidationError({"username": ["Enter a different username."]})
    try:
        normalize_liberian_phone(alias)
    except InvalidLiberianPhone:
        pass
    else:
        raise ValidationError({"username": ["Enter a different username."]})
    if not _alias_free(alias, door, school, exclude_user_id=exclude_user_id):
        raise ValidationError({"username": ["That username is already in use."]})
    return alias


def open_direct_account(
    *,
    actor,
    door,
    school,
    role,
    password,
    display_name,
    email=None,
    phone=None,
    login_alias=None,
):
    """Create an active account with an office password."""
    if not actor_can_grant(actor, role):
        raise EnvelopeError(403, "permission_denied", "You cannot grant that role.")
    alias = ""
    if login_alias:
        alias = validate_login_alias(
            login_alias,
            door=door,
            school=school,
            allow_school_id=True,
        )
    address = _optional_email(email)
    number = _optional_phone(phone)
    if not address and not alias:
        raise ValidationError(
            {"username": ["A sign-in id is required without an email."]}
        )
    user = User.objects.create_user(
        address,
        None,
        app_scope=_scope_for(door),
        school=school if door == DOOR_SCHOOL else None,
        phone=number,
        login_alias=alias,
        display_name=(display_name or "").strip(),
        is_active=True,
        password_change_required=True,
    )
    _set_validated_password(user, password)
    user.password_change_required = True
    user.save(update_fields=["password", "password_change_required"])
    RoleMembership.objects.get_or_create(user=user, role=role)
    return user


def set_office_password(*, actor, target, password, login_alias=None):
    """Set or reset a temporary office password for an existing account."""
    if not actor_can_reset_password(actor, target) and not _opening_first_password(
        actor, target
    ):
        raise EnvelopeError(403, "permission_denied", "You cannot reset that password.")
    if login_alias is not None:
        door = _door_for(target)
        school = target.school
        alias = validate_login_alias(
            login_alias,
            door=door,
            school=school,
            exclude_user_id=target.pk,
            allow_school_id=True,
        )
        target.login_alias = alias
    _set_validated_password(target, password)
    target.password_change_required = True
    target.is_active = True
    target.save(update_fields=["password", "password_change_required", "is_active", "login_alias"])
    PasswordResetToken.objects.filter(user=target, used_at__isnull=True).update(
        used_at=timezone.now()
    )
    if RoleMembership.Role.PARENT not in set(
        target.memberships.values_list("role", flat=True)
    ):
        InviteToken.objects.filter(user=target, used_at__isnull=True).delete()
    revoke_all_sessions(target)
    return target


def staff_send_reset_link(*, actor, target, door, school):
    if not actor_can_reset_password(actor, target):
        raise EnvelopeError(403, "permission_denied", "You cannot reset that password.")
    if not target.email and not target.phone:
        raise ValidationError(
            {"login": ["This account has no email or phone for a reset link."]}
        )
    login = target.email or target.phone
    return request_password_reset(door=door, school=school, login=login)


def change_own_password(*, user, current_password, new_password):
    if not isinstance(current_password, str) or not user.check_password(current_password):
        raise ValidationError({"current_password": ["Enter your current password."]})
    if not isinstance(new_password, str) or new_password == "":
        raise ValidationError({"new_password": ["Enter a new password."]})
    if current_password == new_password:
        raise ValidationError({"new_password": ["Choose a different password."]})
    try:
        validate_password(new_password, user)
    except DjangoValidationError as exc:
        raise ValidationError({"new_password": list(exc.messages)}) from exc
    user.set_password(new_password)
    user.password_change_required = False
    user.save(update_fields=["password", "password_change_required"])
    return user


def generate_office_password():
    """Client-side helper seed; the server never invents a password on save."""
    while True:
        raw = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(14))
        if any(c.islower() for c in raw) and any(c.isupper() for c in raw) and any(
            c.isdigit() for c in raw
        ):
            return raw


def sync_user_contacts(user, *, email=None, phone=None, login_alias=None):
    """Copy profile contact fields onto the linked login."""
    if email is not None:
        user.email = _optional_email(email)
    if phone is not None:
        user.phone = _optional_phone(phone)
    if login_alias is not None:
        if login_alias == "":
            raise ValidationError({"username": ["Username cannot be cleared."]})
        user.login_alias = validate_login_alias(
            login_alias,
            door=_door_for(user),
            school=user.school,
            exclude_user_id=user.pk,
            allow_school_id=True,
        )
    if not user.email and not user.login_alias:
        raise ValidationError(
            {"email": ["Email or a sign-in id is required."]}
        )
    user.save()
    return user


def _opening_first_password(actor, target):
    """Principal/registrar opening the first password is also a grant."""
    roles = set(target.memberships.values_list("role", flat=True))
    if not roles:
        return False
    role = next(iter(roles))
    return actor_can_grant(actor, role)


def _name_base(full_name):
    parts = []
    for chunk in re.split(r"\s+", (full_name or "").strip()):
        cleaned = re.sub(r"[^a-z0-9]", "", chunk.lower())
        if cleaned:
            parts.append(cleaned)
    return ".".join(parts)


def _alias_free(alias, door, school, *, exclude_user_id=None):
    query = _bucket(door, school).filter(login_alias__iexact=alias)
    if exclude_user_id is not None:
        query = query.exclude(pk=exclude_user_id)
    return not query.exists()


def _bucket(door, school):
    if door == DOOR_DEMO:
        return User.objects.filter(app_scope=User.AppScope.DEMO, school__isnull=True)
    if door == DOOR_PLATFORM:
        return User.objects.filter(app_scope=User.AppScope.CORE, school__isnull=True)
    return User.objects.filter(app_scope=User.AppScope.CORE, school=school)


def _door_for(user):
    if user.app_scope == User.AppScope.DEMO:
        return DOOR_DEMO
    if user.school_id is None:
        return DOOR_PLATFORM
    return DOOR_SCHOOL


def _scope_for(door):
    if door == DOOR_DEMO:
        return User.AppScope.DEMO
    return User.AppScope.CORE


def _optional_email(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValidationError({"email": ["Enter an email address."]})
    return value.strip().lower() or None


def _optional_phone(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValidationError({"phone": ["Enter a Liberian phone number."]})
    try:
        return normalize_liberian_phone(value)
    except InvalidLiberianPhone as exc:
        raise ValidationError({"phone": ["Enter a Liberian phone number."]}) from exc
