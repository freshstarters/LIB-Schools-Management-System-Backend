"""Direct office accounts, ID sign-in, and password-reset permissions."""

import uuid

from django.core import mail
from django.test import TestCase, override_settings

from core.models import RoleMembership, User
from core.tests.support import bearer_for
from core.tests.test_auth import DEMO_CONFIG, DEMO_ME, PASSWORD, post_json
from demo.models import StaffProfile
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

LOGIN = "/api/demo/v1/auth/login/"
PASSWORD_CHANGE = "/api/demo/v1/auth/password/"
STUDENTS = "/api/demo/v1/students/"
TEACHERS = "/api/demo/v1/teachers/"
PARENTS = "/api/demo/v1/parents/"
INVITE = "/api/demo/v1/auth/invites/"
ACCEPT = "/api/demo/v1/auth/invites/accept/"
ACCOUNT_RESET = "/api/demo/v1/auth/accounts/{user_id}/reset-password/"

OFFICE_PASSWORD = "Correct-horse-battery-9"
PERSONAL_PASSWORD = "Different-horse-battery-9"


def _person(email, role, *, password=PASSWORD):
    user = User.objects.create_user(
        email,
        password,
        app_scope=User.AppScope.DEMO,
        display_name=email.split("@")[0].replace(".", " ").title(),
    )
    RoleMembership.objects.create(user=user, role=role)
    return user


def _auth(user, role):
    return {"HTTP_AUTHORIZATION": bearer_for(user, role)}


def _idem():
    return {"HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4())}


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_CONFIGURED=True,
)
class DirectAccountTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        from demo.models import Campus, Classroom

        self.principal = _person("samuel.kollie@gojo.test", "principal")
        self.registrar = _person("beatrice.toe@gojo.test", "registrar")
        self.vp_affairs = _person("roberts.kumeh@gojo.test", "vice_principal_student_affairs")
        self.vp_admin = _person("wallace.dolo@gojo.test", "vice_principal_administration")
        self.paynesville = Campus.objects.get(code="paynesville")
        self.classroom = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 6",
            section_name="A",
        )

    def _enroll(self, name="Id Sign-In Student", **extra):
        body = {
            "full_name": name,
            "campus_id": str(self.paynesville.pk),
            "classroom_id": str(self.classroom.pk),
            "date_of_birth": "2014-05-01",
            "gender": "female",
            **extra,
        }
        response = self.client.post(
            STUDENTS,
            data=body,
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
            **_idem(),
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def _open_student_account(self, student_id, *, actor=None):
        actor = actor or self.registrar
        return self.client.post(
            f"{STUDENTS}{student_id}/account/",
            data={"password": OFFICE_PASSWORD},
            content_type="application/json",
            **_auth(actor, highest_role(actor)),
            **_idem(),
        )

    def _create_staff(self, **extra):
        body = {
            "full_name": "Aaron Cooper",
            "role": "teacher",
            "job_title": "Physics Teacher",
            "phone": "0775550091",
            **extra,
        }
        response = self.client.post(
            TEACHERS,
            data=body,
            content_type="application/json",
            **_auth(self.principal, "principal"),
            **_idem(),
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def _create_guardian(self, **extra):
        body = {
            "full_name": "Mary Pewee",
            "phone": "0775550103",
            **extra,
        }
        response = self.client.post(
            PARENTS,
            data=body,
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
            **_idem(),
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_student_id_sign_in_and_password_change(self):
        row = self._enroll()
        opened = self._open_student_account(row["id"])
        self.assertEqual(opened.status_code, 200, opened.content)
        code = row["student_code"]

        signed_in = post_json(
            self.client,
            LOGIN,
            {"login": code, "password": OFFICE_PASSWORD},
        )
        self.assertEqual(signed_in.status_code, 200, signed_in.content)
        body = signed_in.json()
        self.assertTrue(body["user"]["password_change_required"])
        access = body["access"]

        me = self.client.get(DEMO_ME, HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(me.status_code, 200, me.content)
        self.assertEqual(me.json()["user"]["role"], "student")

        config = self.client.get(DEMO_CONFIG)
        changed = post_json(
            self.client,
            PASSWORD_CHANGE,
            {
                "current_password": OFFICE_PASSWORD,
                "new_password": PERSONAL_PASSWORD,
            },
            HTTP_AUTHORIZATION=f"Bearer {access}",
            HTTP_X_CSRFTOKEN=config.json()["csrf_token"],
        )
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertFalse(changed.json()["user"]["password_change_required"])
        user = User.objects.get(pk=body["user"]["id"])
        self.assertFalse(user.password_change_required)

    def test_registrar_cannot_create_staff_or_invite_teacher(self):
        blocked_staff = self.client.post(
            TEACHERS,
            data={
                "full_name": "Blocked Teacher",
                "role": "teacher",
                "phone": "0775550088",
            },
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
            **_idem(),
        )
        self.assertEqual(blocked_staff.status_code, 403)

        blocked_invite = post_json(
            self.client,
            INVITE,
            {
                "email": "invited.teacher@gojo.test",
                "role": "teacher",
                "display_name": "Invited Teacher",
            },
            HTTP_AUTHORIZATION=bearer_for(self.registrar, "registrar"),
        )
        self.assertEqual(blocked_invite.status_code, 403)

    def test_registrar_can_open_student_account(self):
        row = self._enroll("Registrar Opened")
        opened = self._open_student_account(row["id"], actor=self.registrar)
        self.assertEqual(opened.status_code, 200, opened.content)
        self.assertEqual(opened.json()["portal_status"], "active")

    def test_vp_student_affairs_cannot_reset_passwords(self):
        staff = self._create_staff(phone="0775550092")
        self.client.post(
            f"{TEACHERS}{staff['id']}/account/",
            data={"password": OFFICE_PASSWORD},
            content_type="application/json",
            **_auth(self.principal, "principal"),
            **_idem(),
        )
        profile = StaffProfile.objects.get(pk=staff["id"])
        denied_path = self.client.post(
            f"{TEACHERS}{staff['id']}/reset-password/",
            data={"password": PERSONAL_PASSWORD},
            content_type="application/json",
            **_auth(self.vp_affairs, "vice_principal_student_affairs"),
            **_idem(),
        )
        self.assertEqual(denied_path.status_code, 403)
        denied_account = post_json(
            self.client,
            ACCOUNT_RESET.format(user_id=profile.user_id),
            {"password": PERSONAL_PASSWORD},
            HTTP_AUTHORIZATION=bearer_for(
                self.vp_affairs,
                "vice_principal_student_affairs",
            ),
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        self.assertEqual(denied_account.status_code, 403)

    def test_vp_administration_resets_teacher_not_registrar(self):
        staff = self._create_staff(phone="0775550093")
        self.client.post(
            f"{TEACHERS}{staff['id']}/account/",
            data={"password": OFFICE_PASSWORD},
            content_type="application/json",
            **_auth(self.principal, "principal"),
            **_idem(),
        )
        allowed = self.client.post(
            f"{TEACHERS}{staff['id']}/reset-password/",
            data={"password": PERSONAL_PASSWORD},
            content_type="application/json",
            **_auth(self.vp_admin, "vice_principal_administration"),
            **_idem(),
        )
        self.assertEqual(allowed.status_code, 200, allowed.content)
        profile = StaffProfile.objects.get(pk=staff["id"])
        profile.user.refresh_from_db()
        self.assertTrue(profile.user.check_password(PERSONAL_PASSWORD))

        blocked = self.client.post(
            ACCOUNT_RESET.format(user_id=self.registrar.pk),
            data={"password": PERSONAL_PASSWORD},
            content_type="application/json",
            **_auth(self.vp_admin, "vice_principal_administration"),
            **_idem(),
        )
        self.assertEqual(blocked.status_code, 403)

    def test_staff_code_login_after_direct_account(self):
        staff = self._create_staff(phone="0775550094", email="")
        self.client.post(
            f"{TEACHERS}{staff['id']}/account/",
            data={"password": OFFICE_PASSWORD},
            content_type="application/json",
            **_auth(self.principal, "principal"),
            **_idem(),
        )
        signed_in = post_json(
            self.client,
            LOGIN,
            {"login": staff["staff_code"], "password": OFFICE_PASSWORD},
        )
        self.assertEqual(signed_in.status_code, 200, signed_in.content)
        self.assertTrue(signed_in.json()["user"]["password_change_required"])

    def test_parent_username_login(self):
        guardian = self._create_guardian(email="mary.pewee@gojo.test")
        opened = self.client.post(
            f"{PARENTS}{guardian['id']}/account/",
            data={"password": OFFICE_PASSWORD, "username": "mpewee"},
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
            **_idem(),
        )
        self.assertEqual(opened.status_code, 200, opened.content)
        signed_in = post_json(
            self.client,
            LOGIN,
            {"login": "mpewee", "password": OFFICE_PASSWORD},
        )
        self.assertEqual(signed_in.status_code, 200, signed_in.content)
        self.assertEqual(signed_in.json()["user"]["login_alias"], "mpewee")

    def test_invite_accept_clears_password_change_required(self):
        created = post_json(
            self.client,
            INVITE,
            {
                "email": "fresh.parent@gojo.test",
                "role": "parent",
                "display_name": "Fresh Parent",
            },
            HTTP_AUTHORIZATION=bearer_for(self.principal, "principal"),
        )
        self.assertEqual(created.status_code, 201, created.content)
        raw = mail.outbox[-1].body.split("invite token is ", 1)[1].split(".", 1)[0].strip()
        accepted = post_json(
            self.client,
            ACCEPT,
            {"token": raw, "password": PERSONAL_PASSWORD, "username": "freshparent"},
        )
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertFalse(accepted.json()["user"]["password_change_required"])
        invited = User.objects.get(email="fresh.parent@gojo.test")
        self.assertFalse(invited.password_change_required)
        self.assertTrue(invited.is_active)


def highest_role(user):
    from core.helpers.permissions import ROLE_ORDER

    held = set(user.memberships.values_list("role", flat=True))
    for role in ROLE_ORDER:
        if role in held:
            return role
    return ""