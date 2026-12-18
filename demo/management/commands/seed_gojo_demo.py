"""Create Gojo Institute's staff and campus population for local development."""

import os
import uuid

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import RoleMembership, User
from core.models.platform import account_username
from demo.models import Campus
from demo.service.avatar_seed import seed_profile_avatars
from demo.service.dashboard_seed import seed_dashboard_domain
from demo.service.grades_seed import seed_grades_domain
from demo.service.guardian_seed import seed_family_guardians
from demo.service.id_accounts_seed import seed_id_accounts
from demo.service.population import population_plan
from demo.service.school_service import ensure_school_profile

ACCOUNTS = (
    ("satoru.gojo@gojo.test", "Satoru Gojo", RoleMembership.Role.PRINCIPAL, None),
    ("beatrice.toe@gojo.test", "Beatrice Toe", RoleMembership.Role.REGISTRAR, None),
    ("joseph.freeman@gojo.test", "Joseph Freeman", RoleMembership.Role.BUSINESS_MANAGER, None),
    (
        "demiz.kweh@gojo.test",
        "Demiz Kweh",
        RoleMembership.Role.VICE_PRINCIPAL_INSTRUCTION,
        None,
    ),
    (
        "roberts.kumeh@gojo.test",
        "Roberts Kumeh",
        RoleMembership.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS,
        None,
    ),
    (
        "wallace.dolo@gojo.test",
        "Wallace Dolo",
        RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION,
        None,
    ),
    ("grace.johnson@gojo.test", "Grace Johnson", RoleMembership.Role.TEACHER, "gardnersville"),
    ("martha.williams@gojo.test", "Martha Williams", RoleMembership.Role.SUPPORT_STAFF, None),
)
DEV_EMAIL = "dev@gojo.test"
DEV_ALIAS = "dev"
DEV_NAME = "Developer"
DEV_DEMO_ROLES = (
    RoleMembership.Role.PRINCIPAL,
    RoleMembership.Role.REGISTRAR,
    RoleMembership.Role.BUSINESS_MANAGER,
    RoleMembership.Role.VICE_PRINCIPAL_INSTRUCTION,
    RoleMembership.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS,
    RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION,
    RoleMembership.Role.SUPPORT_STAFF,
)
BATCH = 500


class Command(BaseCommand):
    help = "Create Gojo Institute's staff and the campus student and teacher logins."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_gojo_demo runs only when DEBUG is true.")
        password = os.environ.get("SEED_GOJO_PASSWORD", "").strip()
        if not password:
            raise CommandError("SEED_GOJO_PASSWORD is required.")
        ensure_school_profile()
        campuses = {campus.code: campus for campus in Campus.objects.all()}
        for email, name, role, campus_code in ACCOUNTS:
            user = User.objects.filter(email=email, app_scope=User.AppScope.DEMO).first()
            if user is None:
                user = User.objects.create_user(
                    email,
                    password,
                    app_scope=User.AppScope.DEMO,
                    display_name=name,
                )
            campus_id = None if campus_code is None else campuses[campus_code].pk
            membership, _created = RoleMembership.objects.get_or_create(user=user, role=role)
            if membership.campus_id != campus_id:
                membership.campus_id = campus_id
                membership.save(update_fields=["campus_id"])
            self.stdout.write(f"{email} {role}")
        _seed_dev_accounts(password)
        self.stdout.write(f"{DEV_EMAIL} dev")
        created = _create_population(password, campuses)
        self.stdout.write(f"population {created}")
        call_command("backfill_demo_students", stdout=self.stdout)
        call_command("backfill_demo_staff", stdout=self.stdout)
        ids = seed_id_accounts(password)
        self.stdout.write(f"id_accounts {ids}")
        dashboard = seed_dashboard_domain()
        self.stdout.write(f"dashboard_seed {dashboard}")
        guardians = seed_family_guardians()
        self.stdout.write(f"guardian_seed {guardians}")
        grades = seed_grades_domain()
        self.stdout.write(f"grades_seed {grades}")
        avatars = seed_profile_avatars()
        self.stdout.write(f"avatar_seed {avatars}")


def _create_population(password, campuses):
    plan = population_plan()
    emails = [row["email"] for row in plan]
    existing = set(
        User.objects.filter(app_scope=User.AppScope.DEMO, email__in=emails).values_list(
            "email",
            flat=True,
        )
    )
    missing = [row for row in plan if row["email"] not in existing]
    if not missing:
        return 0
    password_hash = make_password(password)
    created = 0
    with transaction.atomic():
        for start in range(0, len(missing), BATCH):
            chunk = missing[start : start + BATCH]
            users = [
                User(
                    id=uuid.uuid4(),
                    email=row["email"],
                    username=account_username(row["email"], User.AppScope.DEMO, None),
                    display_name=row["display_name"],
                    app_scope=User.AppScope.DEMO,
                    password=password_hash,
                    is_active=True,
                )
                for row in chunk
            ]
            User.objects.bulk_create(users)
            RoleMembership.objects.bulk_create(
                [
                    RoleMembership(
                        id=uuid.uuid4(),
                        user=user,
                        role=row["role"],
                        campus_id=campuses[row["campus"]].pk,
                    )
                    for user, row in zip(users, chunk)
                ]
            )
            created += len(users)
    return created


def _seed_dev_accounts(password):
    core_dev = User.objects.filter(
        email=DEV_EMAIL,
        app_scope=User.AppScope.CORE,
        school__isnull=True,
    ).first()
    if core_dev is None:
        core_dev = User.objects.create_superuser(
            DEV_ALIAS,
            DEV_EMAIL,
            password,
            display_name=DEV_NAME,
            login_alias=DEV_ALIAS,
        )
    else:
        changed = []
        if not core_dev.is_superuser:
            core_dev.is_superuser = True
            changed.append("is_superuser")
        if not core_dev.is_staff:
            core_dev.is_staff = True
            changed.append("is_staff")
        if core_dev.login_alias != DEV_ALIAS:
            core_dev.login_alias = DEV_ALIAS
            changed.append("login_alias")
        if changed:
            core_dev.save(update_fields=changed)
    RoleMembership.objects.get_or_create(
        user=core_dev,
        role=RoleMembership.Role.PLATFORM_SUPER_ADMIN,
    )

    demo_dev = User.objects.filter(
        email=DEV_EMAIL,
        app_scope=User.AppScope.DEMO,
        school__isnull=True,
    ).first()
    if demo_dev is None:
        demo_dev = User.objects.create_user(
            DEV_EMAIL,
            password,
            app_scope=User.AppScope.DEMO,
            display_name=DEV_NAME,
            login_alias=DEV_ALIAS,
            is_superuser=True,
            is_staff=True,
        )
    else:
        changed = []
        if not demo_dev.is_superuser:
            demo_dev.is_superuser = True
            changed.append("is_superuser")
        if not demo_dev.is_staff:
            demo_dev.is_staff = True
            changed.append("is_staff")
        if demo_dev.login_alias != DEV_ALIAS:
            demo_dev.login_alias = DEV_ALIAS
            changed.append("login_alias")
        if changed:
            demo_dev.save(update_fields=changed)
    for role in DEV_DEMO_ROLES:
        RoleMembership.objects.get_or_create(user=demo_dev, role=role)
