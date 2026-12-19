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
MOSES_EMAIL = "moses.kollie@gojo.test"
MOSES_NAME = "Moses Kollie"
MOSES_ALIAS = "moses.kollie"


def satta_student_code(*, year=None):
    year = year or timezone.localdate().year
    return f"GI-{year}-0000"


def seed_id_accounts(password):
    """Create Satta, Korto (2 children), and Moses Kollie if missing."""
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
        sibling = _ensure_korto_waec_sibling(korto_profile, satta_student)
        moses_user, moses_profile, moses_created = _ensure_moses(password)
        moses_child = _ensure_moses_child(moses_profile, korto_profile, satta_student)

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
            "children_count": StudentGuardianLink.objects.filter(guardian=korto_profile).count(),
            "waec_sibling_code": sibling.student_code if sibling else None,
        },
        "moses": {
            "created": moses_created,
            "email": moses_user.email,
            "login_alias": moses_user.login_alias,
            "child_code": moses_child.student_code if moses_child else None,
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


def _ensure_korto_waec_sibling(korto_profile, satta_student):
    existing = (
        StudentGuardianLink.objects.filter(guardian=korto_profile)
        .exclude(student=satta_student)
        .select_related("student")
        .first()
    )
    if existing is not None:
        return existing.student
    candidate = (
        Student.objects.filter(is_waec_candidate=True)
        .exclude(pk=satta_student.pk)
        .order_by("student_code")
        .first()
    )
    if candidate is None:
        candidate = (
            Student.objects.exclude(pk=satta_student.pk)
            .order_by("student_code")
            .first()
        )
    if candidate is None:
        return None
    StudentGuardianLink.objects.get_or_create(
        student=candidate,
        guardian=korto_profile,
        defaults={
            "relationship": StudentGuardianLink.Relationship.MOTHER,
            "is_primary": False,
            "is_financial_responsible": True,
        },
    )
    return candidate


def _ensure_moses(password):
    user = User.objects.filter(
        app_scope=User.AppScope.DEMO,
        email=MOSES_EMAIL,
    ).first()
    if user is None:
        user = User.objects.filter(
            app_scope=User.AppScope.DEMO,
            login_alias=MOSES_ALIAS,
        ).first()
    created = False
    if user is None:
        user = User.objects.create_user(
            MOSES_EMAIL,
            password,
            app_scope=User.AppScope.DEMO,
            display_name=MOSES_NAME,
            login_alias=MOSES_ALIAS,
        )
        created = True
    RoleMembership.objects.get_or_create(
        user=user,
        role=RoleMembership.Role.PARENT,
    )
    profile = GuardianProfile.objects.filter(user=user).first()
    if profile is None:
        profile = GuardianProfile.objects.filter(portal_username=MOSES_ALIAS).first()
    if profile is None:
        profile = GuardianProfile.objects.create(
            user=user,
            full_name=MOSES_NAME,
            phone="+231775990001",
            whatsapp_phone="+231775990001",
            email=MOSES_EMAIL,
            portal_username=MOSES_ALIAS,
            residential_zone="Sinkor & Central",
            occupation="Accountant",
            sms_consent=True,
            email_consent=True,
            status=GuardianProfile.Status.ACTIVE,
        )
        created = True
    elif profile.user_id != user.pk:
        profile.user = user
        profile.save(update_fields=["user", "updated_at"])
    return user, profile, created


def _ensure_moses_child(moses_profile, korto_profile, satta_student):
    existing = (
        StudentGuardianLink.objects.filter(guardian=moses_profile)
        .select_related("student")
        .first()
    )
    if existing is not None:
        return existing.student
    korto_ids = list(
        StudentGuardianLink.objects.filter(guardian=korto_profile).values_list(
            "student_id", flat=True
        )
    )
    child = (
        Student.objects.exclude(pk__in=[*korto_ids, satta_student.pk])
        .order_by("student_code")
        .first()
    )
    if child is None:
        return None
    StudentGuardianLink.objects.get_or_create(
        student=child,
        guardian=moses_profile,
        defaults={
            "relationship": StudentGuardianLink.Relationship.FATHER,
            "is_primary": True,
            "is_financial_responsible": True,
        },
    )
    return child
