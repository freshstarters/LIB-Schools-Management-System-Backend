"""Idempotent no-email student and parent accounts for local seed sign-in."""

from datetime import date

from django.db import transaction
from django.utils import timezone

from core.models import RoleMembership, User
from demo.models import (
    Campus,
    GuardianProfile,
    Student,
    StudentGuardianLink,
    StudentWelfare,
)
from demo.service.classroom_seed import evening_science_classroom

SATTA_NAME = "Satta Kamara"
KORTO_NAME = "Korto Flomo"
KORTO_ALIAS = "korto.flomo"


def satta_student_code(*, year=None):
    year = year or timezone.localdate().year
    return f"GI-{year}-0000"


def seed_id_accounts(password):
    """Create Satta and Korto if missing, then pin Satta to the evening class."""
    year = timezone.localdate().year
    code = satta_student_code(year=year)
    alias = code.lower()
    paynesville = Campus.objects.filter(code="paynesville").first()
    if paynesville is None:
        return {"satta": "missing_campus", "korto": "skipped"}

    with transaction.atomic():
        satta_user, satta_student, satta_created = _ensure_satta(
            password, paynesville, code, alias
        )
        korto_user, korto_profile, korto_created = _ensure_korto(password)
        _ensure_guardian_link(satta_student, korto_profile)
        pinned = _pin_satta(satta_student, paynesville)

    return {
        "satta": {
            "created": satta_created,
            "login_alias": satta_user.login_alias,
            "student_code": satta_student.student_code,
            "pinned": pinned,
        },
        "korto": {
            "created": korto_created,
            "login_alias": korto_user.login_alias,
            "portal_username": korto_profile.portal_username,
        },
    }


def _ensure_satta(password, campus, code, alias):
    user = User.objects.filter(
        app_scope=User.AppScope.DEMO,
        login_alias=alias,
    ).first()
    created = False
    if user is None:
        user = User.objects.create_user(
            None,
            password,
            app_scope=User.AppScope.DEMO,
            display_name=SATTA_NAME,
            login_alias=alias,
            password_change_required=True,
        )
        created = True
    membership, _ = RoleMembership.objects.get_or_create(
        user=user,
        role=RoleMembership.Role.STUDENT,
        defaults={"campus_id": campus.pk},
    )
    if membership.campus_id != campus.pk:
        membership.campus_id = campus.pk
        membership.save(update_fields=["campus_id"])

    student = Student.objects.filter(student_code=code).first()
    if student is None:
        student = Student.objects.filter(user=user).first()
    if student is None:
        classroom = evening_science_classroom(campus)
        student = Student.objects.create(
            student_code=code,
            user=user,
            full_name=SATTA_NAME,
            campus=campus,
            current_classroom=classroom,
            status=Student.Status.ACTIVE,
            is_waec_candidate=False,
            date_of_birth=date(timezone.localdate().year - 16, 6, 15),
            gender=Student.Gender.FEMALE,
            catchment_zone="",
            email="",
            phone="",
        )
        StudentWelfare.objects.create(student=student)
        created = True
    else:
        updates = []
        if student.user_id != user.pk:
            student.user = user
            updates.append("user")
        if student.full_name != SATTA_NAME:
            student.full_name = SATTA_NAME
            updates.append("full_name")
        if student.campus_id != campus.pk:
            student.campus = campus
            updates.append("campus")
        if student.student_code != code:
            student.student_code = code
            updates.append("student_code")
        if student.email:
            student.email = ""
            updates.append("email")
        if student.phone:
            student.phone = ""
            updates.append("phone")
        if updates:
            updates.append("updated_at")
            student.save(update_fields=updates)
    return user, student, created


def _ensure_korto(password):
    user = User.objects.filter(
        app_scope=User.AppScope.DEMO,
        login_alias=KORTO_ALIAS,
    ).first()
    created = False
    if user is None:
        user = User.objects.create_user(
            None,
            password,
            app_scope=User.AppScope.DEMO,
            display_name=KORTO_NAME,
            login_alias=KORTO_ALIAS,
            password_change_required=True,
        )
        created = True
    RoleMembership.objects.get_or_create(
        user=user,
        role=RoleMembership.Role.PARENT,
    )

    profile = GuardianProfile.objects.filter(portal_username=KORTO_ALIAS).first()
    if profile is None:
        profile = GuardianProfile.objects.filter(user=user).first()
    if profile is None:
        profile = GuardianProfile.objects.create(
            user=user,
            full_name=KORTO_NAME,
            phone="",
            email="",
            portal_username=KORTO_ALIAS,
            status=GuardianProfile.Status.ACTIVE,
        )
        created = True
    else:
        updates = []
        if profile.user_id != user.pk:
            profile.user = user
            updates.append("user")
        if profile.full_name != KORTO_NAME:
            profile.full_name = KORTO_NAME
            updates.append("full_name")
        if profile.portal_username != KORTO_ALIAS:
            profile.portal_username = KORTO_ALIAS
            updates.append("portal_username")
        if profile.email:
            profile.email = ""
            updates.append("email")
        if profile.phone:
            profile.phone = ""
            updates.append("phone")
        if profile.status != GuardianProfile.Status.ACTIVE:
            profile.status = GuardianProfile.Status.ACTIVE
            updates.append("status")
        if updates:
            updates.append("updated_at")
            profile.save(update_fields=updates)
    return user, profile, created


def _ensure_guardian_link(student, profile):
    link = StudentGuardianLink.objects.filter(
        student=student, guardian=profile
    ).first()
    if link is None:
        StudentGuardianLink.objects.filter(student=student, is_primary=True).update(
            is_primary=False
        )
        StudentGuardianLink.objects.create(
            student=student,
            guardian=profile,
            relationship=StudentGuardianLink.Relationship.MOTHER,
            is_primary=True,
            is_financial_responsible=True,
        )
        return
    updates = []
    if link.relationship != StudentGuardianLink.Relationship.MOTHER:
        link.relationship = StudentGuardianLink.Relationship.MOTHER
        updates.append("relationship")
    if not link.is_primary:
        StudentGuardianLink.objects.filter(student=student, is_primary=True).exclude(
            pk=link.pk
        ).update(is_primary=False)
        link.is_primary = True
        updates.append("is_primary")
    if not link.is_financial_responsible:
        link.is_financial_responsible = True
        updates.append("is_financial_responsible")
    if updates:
        updates.append("updated_at")
        link.save(update_fields=updates)


def _pin_satta(student, campus):
    classroom = evening_science_classroom(campus)
    if classroom is None:
        return False
    if student.current_classroom_id == classroom.pk:
        return True
    student.current_classroom = classroom
    student.save(update_fields=["current_classroom", "updated_at"])
    return True
