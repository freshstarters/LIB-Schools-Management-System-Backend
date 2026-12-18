"""Teachers and administrative staff directory."""

import uuid

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.phone import InvalidLiberianPhone, normalize_liberian_phone
from core.integrations.storage import photo_url
from core.models import InviteToken, RoleMembership, User
from core.service.audit_service import write_audit_event
from core.service.auth import DOOR_DEMO
from core.service.onboarding import issue_invite
from demo.models import (
    Campus,
    ClassSubjectAssignment,
    Classroom,
    Division,
    StaffProfile,
)

ROLE_LABEL = {choice[0]: choice[1] for choice in StaffProfile.Role.choices}
STATUS_LABEL = {choice[0]: choice[1] for choice in StaffProfile.EmploymentStatus.choices}
STAFF_ROLES = frozenset(StaffProfile.Role.values)
WRITE_ROLES = frozenset({RoleMembership.Role.PRINCIPAL})
UPDATE_ROLES = frozenset(
    {
        RoleMembership.Role.PRINCIPAL,
        RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION,
    }
)
READ_ROLES = frozenset(
    {
        RoleMembership.Role.PRINCIPAL,
        RoleMembership.Role.VICE_PRINCIPAL_INSTRUCTION,
        RoleMembership.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS,
        RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION,
        RoleMembership.Role.REGISTRAR,
        RoleMembership.Role.BUSINESS_MANAGER,
        RoleMembership.Role.TEACHER,
        RoleMembership.Role.SUPPORT_STAFF,
    }
)


def allocate_staff_code(*, year=None):
    year = year or timezone.localdate().year
    prefix = f"STF-{year}-"
    with transaction.atomic():
        latest = (
            StaffProfile.objects.select_for_update()
            .filter(staff_code__startswith=prefix)
            .order_by("-staff_code")
            .values_list("staff_code", flat=True)
            .first()
        )
        next_number = 1
        if latest:
            try:
                next_number = int(latest.rsplit("-", 1)[-1]) + 1
            except ValueError:
                next_number = 1
        if next_number > 9999:
            _invalid("staff_code", "Staff ID sequence for this year is exhausted.")
        return f"{prefix}{next_number:04d}"


def staff_for_actor(memberships):
    roles = {row.role for row in memberships}
    if not roles.intersection(READ_ROLES):
        return StaffProfile.objects.none()
    return StaffProfile.objects.select_related("campus", "division", "user").all()


def filtered_staff(memberships, params):
    query = staff_for_actor(memberships)
    q = str(params.get("q") or "").strip()
    if q:
        query = query.filter(
            Q(full_name__icontains=q)
            | Q(staff_code__icontains=q)
            | Q(job_title__icontains=q)
            | Q(email__icontains=q)
            | Q(phone__icontains=q)
        )
    campus = str(params.get("campus") or "").strip()
    if campus:
        campus_uuid = _parse_uuid(campus)
        if campus_uuid is not None:
            query = query.filter(campus_id=campus_uuid)
        else:
            query = query.filter(campus__name=campus)
    division = str(params.get("division") or "").strip()
    if division:
        division_uuid = _parse_uuid(division)
        if division_uuid is not None:
            query = query.filter(Q(division_id=division_uuid) | Q(division__name=division))
        else:
            query = query.filter(division__name=division)
    return query.order_by("staff_code")


def get_staff(memberships, staff_id):
    return staff_for_actor(memberships).filter(pk=staff_id).first()


def _actor_role(memberships):
    roles = {row.role for row in (memberships or [])}
    for candidate in (RoleMembership.Role.PRINCIPAL, RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION):
        if candidate in roles:
            return candidate
    return next(iter(roles), "")


def create_staff(payload, *, actor=None, memberships=None, request=None):
    profile = StaffProfile.objects.create(
        staff_code=allocate_staff_code(),
        full_name=_required_text(payload.get("full_name"), "full_name", max_length=160),
        role=_role(payload.get("role")),
        job_title=_text(payload.get("job_title"), "job_title", max_length=120),
        division=_optional_division(payload.get("division_id")),
        campus=_optional_campus(payload.get("campus_id")),
        qualifications=_text(payload.get("qualifications"), "qualifications", max_length=4000),
        phone=_optional_phone(payload.get("phone"), "phone"),
        email=_optional_email(payload.get("email"), "email"),
        employment_status=StaffProfile.EmploymentStatus.ACTIVE,
    )
    write_audit_event(
        actor=actor,
        role=_actor_role(memberships),
        campus_id=profile.campus_id,
        app_scope="demo",
        module="staff",
        entity_type="StaffProfile",
        entity_id=profile.pk,
        action="staff_created",
        after_json={
            "staff_code": profile.staff_code,
            "full_name": profile.full_name,
            "role": profile.role,
        },
        headline=f"Added staff member {profile.full_name} ({profile.role})",
        request=request,
    )
    return staff_payload(profile)


def update_staff(profile, payload, *, actor=None, memberships=None, request=None):
    before = {
        "full_name": profile.full_name,
        "role": profile.role,
        "job_title": profile.job_title,
        "campus_id": str(profile.campus_id) if profile.campus_id else None,
        "division_id": str(profile.division_id) if profile.division_id else None,
        "phone": profile.phone,
        "email": profile.email,
    }
    if "full_name" in payload:
        profile.full_name = _required_text(payload.get("full_name"), "full_name", max_length=160)
    if "role" in payload:
        profile.role = _role(payload.get("role"))
    if "job_title" in payload:
        profile.job_title = _text(payload.get("job_title"), "job_title", max_length=120)
    if "division_id" in payload:
        profile.division = _optional_division(payload.get("division_id"))
    if "campus_id" in payload:
        profile.campus = _optional_campus(payload.get("campus_id"))
    if "qualifications" in payload:
        profile.qualifications = _text(
            payload.get("qualifications"),
            "qualifications",
            max_length=4000,
        )
    if "phone" in payload:
        profile.phone = _optional_phone(payload.get("phone"), "phone")
    if "email" in payload:
        profile.email = _optional_email(payload.get("email"), "email")
    profile.save()
    if profile.user_id:
        from core.service.accounts import sync_user_contacts

        sync_user_contacts(
            profile.user,
            email=profile.email or None,
            phone=profile.phone or None,
            login_alias=profile.staff_code,
        )
    after = {
        "full_name": profile.full_name,
        "role": profile.role,
        "job_title": profile.job_title,
        "campus_id": str(profile.campus_id) if profile.campus_id else None,
        "division_id": str(profile.division_id) if profile.division_id else None,
        "phone": profile.phone,
        "email": profile.email,
    }
    changed = [k for k in after if before[k] != after[k]]
    if changed:
        role_changed = before["role"] != after["role"]
        write_audit_event(
            actor=actor,
            role=_actor_role(memberships),
            campus_id=profile.campus_id,
            app_scope="demo",
            module="staff",
            entity_type="StaffProfile",
            entity_id=profile.pk,
            action="role_changed" if role_changed else "staff_updated",
            before_json={k: before[k] for k in changed},
            after_json={k: after[k] for k in changed},
            headline=(
                f"Changed role for {profile.full_name} ({before['role']} -> {after['role']})"
                if role_changed
                else f"Updated staff profile for {profile.full_name}"
            ),
            request=request,
        )
    return staff_payload(profile)


def deactivate_staff(profile, *, actor=None, memberships=None, request=None):
    prev_status = profile.employment_status
    profile.employment_status = StaffProfile.EmploymentStatus.INACTIVE
    profile.save(update_fields=["employment_status", "updated_at"])
    if profile.user_id:
        user = profile.user
        if user.is_active:
            user.is_active = False
            user.save(update_fields=["is_active"])
    write_audit_event(
        actor=actor,
        role=_actor_role(memberships),
        campus_id=profile.campus_id,
        app_scope="demo",
        module="staff",
        entity_type="StaffProfile",
        entity_id=profile.pk,
        action="staff_deactivated",
        before_json={"employment_status": prev_status},
        after_json={"employment_status": profile.employment_status},
        headline=f"Deactivated staff member {profile.full_name}",
        request=request,
    )
    return staff_payload(profile)


def reactivate_staff(profile, *, actor=None, memberships=None, request=None):
    prev_status = profile.employment_status
    profile.employment_status = StaffProfile.EmploymentStatus.ACTIVE
    profile.save(update_fields=["employment_status", "updated_at"])
    if profile.user_id:
        user = profile.user
        if user.has_usable_password() and not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
    write_audit_event(
        actor=actor,
        role=_actor_role(memberships),
        campus_id=profile.campus_id,
        app_scope="demo",
        module="staff",
        entity_type="StaffProfile",
        entity_id=profile.pk,
        action="staff_reactivated",
        before_json={"employment_status": prev_status},
        after_json={"employment_status": profile.employment_status},
        headline=f"Reactivated staff member {profile.full_name}",
        request=request,
    )
    return staff_payload(profile)


def send_staff_invite(*, actor, profile):
    if profile.employment_status == StaffProfile.EmploymentStatus.INACTIVE:
        raise EnvelopeError(400, "staff_inactive", "Reactivate this staff member before inviting.")
    if not profile.email:
        _invalid("email", "Email is required to send an invite.")
    if profile.user_id and profile.user and profile.user.has_usable_password():
        raise EnvelopeError(
            400,
            "account_exists",
            "This staff member already has a password. Send a reset instead.",
        )
    result = issue_invite(
        actor=actor,
        door=DOOR_DEMO,
        school=None,
        email=profile.email,
        role=profile.role,
        display_name=profile.full_name,
        phone=profile.phone or None,
    )
    user = User.objects.filter(pk=result["user_id"]).first()
    if user is not None:
        user.login_alias = profile.staff_code.lower()
        user.save(update_fields=["login_alias"])
        if profile.user_id != user.pk:
            profile.user = user
            profile.save(update_fields=["user", "updated_at"])
    return staff_payload(profile)


def open_staff_account(*, actor, profile, password):
    if profile.employment_status == StaffProfile.EmploymentStatus.INACTIVE:
        raise EnvelopeError(400, "staff_inactive", "Reactivate this staff member first.")
    if profile.user_id and profile.user and profile.user.is_active and profile.user.has_usable_password():
        raise EnvelopeError(400, "account_exists", "This staff member already has a login.")
    now = timezone.now()
    if profile.user_id and InviteToken.objects.filter(
        user=profile.user,
        used_at__isnull=True,
        expires_at__gt=now,
    ).exists():
        raise EnvelopeError(
            400,
            "invite_pending",
            "An invite is already pending. Revoke it before setting a password.",
        )
    from core.service.accounts import open_direct_account, set_office_password

    if profile.user_id:
        set_office_password(actor=actor, target=profile.user, password=password)
        profile.user.login_alias = profile.staff_code.lower()
        if profile.email:
            profile.user.email = profile.email.lower()
        if profile.phone:
            from core.helpers.phone import normalize_liberian_phone

            profile.user.phone = normalize_liberian_phone(profile.phone)
        profile.user.save()
        return staff_payload(profile)
    user = open_direct_account(
        actor=actor,
        door=DOOR_DEMO,
        school=None,
        role=profile.role,
        password=password,
        display_name=profile.full_name,
        email=profile.email or None,
        phone=profile.phone or None,
        login_alias=profile.staff_code,
    )
    profile.user = user
    profile.save(update_fields=["user", "updated_at"])
    return staff_payload(profile)


def reset_staff_password(*, actor, profile, password=None, mode="password"):
    if not profile.user_id:
        raise EnvelopeError(400, "no_account", "Open an account before resetting.")
    from core.service.accounts import set_office_password, staff_send_reset_link

    if mode == "link":
        return staff_send_reset_link(
            actor=actor,
            target=profile.user,
            door=DOOR_DEMO,
            school=None,
        )
    set_office_password(actor=actor, target=profile.user, password=password)
    return staff_payload(profile)


def staff_payload(profile):
    return {
        "id": str(profile.pk),
        "staff_code": profile.staff_code,
        "full_name": profile.full_name,
        "role": profile.role,
        "role_label": ROLE_LABEL.get(profile.role, profile.role),
        "job_title": profile.job_title,
        "division_id": str(profile.division_id) if profile.division_id else None,
        "division": profile.division.name if profile.division_id else None,
        "campus_id": str(profile.campus_id) if profile.campus_id else None,
        "campus_name": profile.campus.name if profile.campus_id else None,
        "qualifications": profile.qualifications,
        "phone": profile.phone,
        "email": profile.email,
        "employment_status": profile.employment_status,
        "employment_status_label": STATUS_LABEL.get(
            profile.employment_status,
            profile.employment_status,
        ),
        "portal_status": portal_status(profile),
        "user_id": str(profile.user_id) if profile.user_id else None,
        "avatar_url": photo_url(getattr(profile.user, "avatar", None)) if profile.user_id else "",
        "homerooms": _homerooms(profile),
        "subjects": _subjects(profile),
        "updated_at": profile.updated_at.isoformat(),
    }


def portal_status(profile):
    if profile.employment_status == StaffProfile.EmploymentStatus.INACTIVE:
        return "inactive"
    user = profile.user
    if user is None:
        return "not_invited"
    if user.is_active:
        return "active"
    now = timezone.now()
    if InviteToken.objects.filter(
        user=user,
        used_at__isnull=True,
        expires_at__gt=now,
    ).exists():
        return "invited"
    return "not_invited"


def _homerooms(profile):
    if not profile.user_id:
        return []
    rows = (
        Classroom.objects.select_related("grade_level", "campus")
        .filter(homeroom_teacher_id=profile.user_id)
        .order_by("grade_level__sort_order", "section_name")
    )
    return [
        {
            "id": str(row.pk),
            "name": row.display_name,
            "campus_name": row.campus.name,
        }
        for row in rows
    ]


def _subjects(profile):
    if not profile.user_id:
        return []
    rows = (
        ClassSubjectAssignment.objects.select_related(
            "subject",
            "classroom__grade_level",
            "classroom__campus",
        )
        .filter(teacher_id=profile.user_id)
        .order_by("subject__sort_order", "subject__name")
    )
    return [
        {
            "id": str(row.pk),
            "subject": row.subject.name,
            "classroom": row.classroom.display_name,
            "campus_name": row.classroom.campus.name,
        }
        for row in rows
    ]


def _role(raw):
    value = str(raw or "").strip().lower()
    if value not in STAFF_ROLES:
        _invalid("role", "Choose a valid staff role.")
    return value


def _parse_uuid(raw):
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        return None


def _optional_division(raw):
    if raw in (None, ""):
        return None
    text = str(raw).strip()
    parsed = _parse_uuid(text)
    if parsed is not None:
        division = Division.objects.filter(pk=parsed).first()
    else:
        division = Division.objects.filter(name=text).first()
    if division is None:
        _invalid("division_id", "Division was not found.")
    return division


def _optional_campus(raw):
    if raw in (None, ""):
        return None
    text = str(raw).strip()
    parsed = _parse_uuid(text)
    if parsed is not None:
        campus = Campus.objects.filter(pk=parsed).first()
    else:
        campus = Campus.objects.filter(name=text).first()
    if campus is None:
        _invalid("campus_id", "Campus was not found.")
    return campus


def _optional_email(raw, field):
    if raw in (None, ""):
        return ""
    value = _text(raw, field, max_length=254).lower()
    if value and "@" not in value:
        _invalid(field, "Enter a valid email.")
    return value


def _optional_phone(raw, field):
    if raw in (None, ""):
        return ""
    try:
        return normalize_liberian_phone(str(raw))
    except InvalidLiberianPhone as exc:
        raise ValidationError({field: [str(exc)]}) from exc


def _required_text(raw, field, *, max_length=200):
    value = _text(raw, field, max_length=max_length)
    if not value:
        _invalid(field, "This field is required.")
    return value


def _text(raw, field, *, max_length=2000):
    if raw is None:
        return ""
    value = str(raw).strip()
    if len(value) > max_length:
        _invalid(field, f"Must be at most {max_length} characters.")
    return value


def _invalid(field, message):
    raise ValidationError({field: [message]})
