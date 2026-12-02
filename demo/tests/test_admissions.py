"""Admissions pipeline API, stage transition, and atomic enrollment tests."""

from decimal import Decimal

from django.test import TestCase, override_settings

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AdmissionApplicant,
    Campus,
    Classroom,
    GradeLevel,
    GuardianProfile,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

ADMISSIONS_URL = "/api/demo/v1/admissions/"
SEARCH_URL = "/api/demo/v1/search/"


def _person(email, role, campus=None):
    user = User.objects.create_user(
        email,
        "password-123",
        app_scope=User.AppScope.DEMO,
        display_name=email.split("@")[0].replace(".", " ").title(),
    )
    RoleMembership.objects.create(
        user=user,
        role=role,
        campus_id=None if campus is None else campus.pk,
    )
    return user


def _auth(user, role):
    return {"HTTP_AUTHORIZATION": bearer_for(user, role)}


@override_settings(
    STORAGE_BACKEND="local",
    DEBUG=True,
    CELERY_BROKER_URL="",
    REDIS_URL="",
)
class AdmissionsPipelineTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.config = SchoolConfig.objects.select_related("academic_year").get()
        self.year = self.config.academic_year
        self.sinkor = Campus.objects.get(code="sinkor")
        self.paynesville = Campus.objects.get(code="paynesville")
        self.grade_1 = GradeLevel.objects.get(name="Grade 1")
        self.grade_9 = GradeLevel.objects.get(name="Grade 9")
        self.grade_12 = GradeLevel.objects.get(name="Grade 12")
        self.nursery = GradeLevel.objects.get(name="Nursery")

        self.principal = _person("principal.adm@gojo.test", "principal")
        self.registrar = _person("registrar.adm@gojo.test", "registrar")
        self.bursar = _person("bursar.adm@gojo.test", "business_manager")
        self.teacher = _person("teacher.adm@gojo.test", "teacher")
        self.parent_user = _person("parent.adm@gojo.test", "parent")
        self.sinkor_registrar = _person(
            "sinkor.reg@gojo.test", "registrar", campus=self.sinkor
        )

    def _create_applicant(self, **overrides):
        defaults = {
            "full_name": "Korto Mulbah",
            "date_of_birth": "2016-05-14",
            "gender": "female",
            "target_campus": self.paynesville,
            "target_grade": self.grade_1,
            "previous_school": "Sinkor Community School",
            "guardian_name": "Martha Mulbah",
            "guardian_phone": "+231775550144",
            "stage": AdmissionApplicant.Stage.INQUIRY,
        }
        defaults.update(overrides)
        return AdmissionApplicant.objects.create(**defaults)

    def test_role_permissions_and_campus_scoping(self):
        app_sinkor = self._create_applicant(full_name="Sinkor Child", target_campus=self.sinkor)
        app_payne = self._create_applicant(
            full_name="Paynesville Child", target_campus=self.paynesville
        )

        # Teacher & Parent denied
        for user, role in ((self.teacher, "teacher"), (self.parent_user, "parent")):
            res = self.client.get(ADMISSIONS_URL, **_auth(user, role))
            self.assertEqual(res.status_code, 403)

        # Business Manager read-only
        res = self.client.get(ADMISSIONS_URL, **_auth(self.bursar, "business_manager"))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["permissions"]["can_write"])

        res_post = self.client.post(
            ADMISSIONS_URL,
            data={"full_name": "Denied"},
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(res_post.status_code, 403)

        # Campus-scoped registrar only sees Sinkor applicant
        res_scoped = self.client.get(
            ADMISSIONS_URL, **_auth(self.sinkor_registrar, "registrar")
        )
        self.assertEqual(res_scoped.status_code, 200)
        ids = {row["id"] for row in res_scoped.json()["applicants"]}
        self.assertIn(str(app_sinkor.pk), ids)
        self.assertNotIn(str(app_payne.pk), ids)

        # Campus-scoped registrar cannot fetch Paynesville applicant
        res_other = self.client.get(
            f"{ADMISSIONS_URL}{app_payne.pk}/", **_auth(self.sinkor_registrar, "registrar")
        )
        self.assertEqual(res_other.status_code, 404)

    def test_create_update_delete_and_archive_filters(self):
        # Create via API with Liberian phone normalization
        res = self.client.post(
            ADMISSIONS_URL,
            data={
                "full_name": "Samuel Wreh",
                "date_of_birth": "2012-03-10",
                "gender": "male",
                "target_campus_id": str(self.sinkor.pk),
                "target_grade_id": str(self.grade_9.pk),
                "previous_school": "St. Mary High",
                "guardian_name": "Martha Wreh",
                "guardian_phone": "0770123456",
                "stage": "application",
                "placement_test_score": "84.5",
                "notes": "Strong math placement.",
            },
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual(body["guardian_phone"], "+231770123456")
        self.assertEqual(body["stage"], "application")
        self.assertEqual(body["placement_test_score"], 84.5)
        app_id = body["id"]

        # Move to Waitlisted archive status
        res_stage = self.client.post(
            f"{ADMISSIONS_URL}{app_id}/stage/",
            data={"stage": "waitlisted"},
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res_stage.status_code, 200)
        self.assertEqual(res_stage.json()["stage"], "waitlisted")
        self.assertTrue(res_stage.json()["is_archived"])

        # Active list excludes archived by default; archive=archived returns waitlisted
        active_list = self.client.get(ADMISSIONS_URL, **_auth(self.registrar, "registrar")).json()
        self.assertEqual(len(active_list["applicants"]), 0)
        self.assertEqual(active_list["summary"]["archived"], 1)

        archived_list = self.client.get(
            f"{ADMISSIONS_URL}?archive=archived", **_auth(self.registrar, "registrar")
        ).json()
        self.assertEqual(len(archived_list["applicants"]), 1)
        self.assertEqual(archived_list["applicants"][0]["id"], app_id)

        # Delete non-enrolled applicant succeeds
        res_del = self.client.delete(
            f"{ADMISSIONS_URL}{app_id}/", **_auth(self.registrar, "registrar")
        )
        self.assertEqual(res_del.status_code, 204)
        self.assertFalse(AdmissionApplicant.objects.filter(pk=app_id).exists())

    def test_enroll_requires_accepted_unless_accept_and_enroll(self):
        app = self._create_applicant(stage=AdmissionApplicant.Stage.PLACEMENT_TEST)

        # Direct enroll without accept_and_enroll fails with 400
        res = self.client.post(
            f"{ADMISSIONS_URL}{app.pk}/enroll/",
            data={},
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "acceptance_required")

        # With accept_and_enroll=True it succeeds atomically
        res_ok = self.client.post(
            f"{ADMISSIONS_URL}{app.pk}/enroll/",
            data={"accept_and_enroll": True},
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res_ok.status_code, 200, res_ok.content)
        self.assertEqual(res_ok.json()["stage"], "enrolled")
        self.assertIsNotNone(res_ok.json()["converted_student_id"])

    def test_atomic_enroll_creates_student_guardian_invoice_and_blocks_repeat(self):
        app = self._create_applicant(
            full_name="Daniel Freeman",
            target_campus=self.paynesville,
            target_grade=self.grade_12,
            gender="male",
            guardian_name="Grace Freeman",
            guardian_phone="+231886112233",
            stage=AdmissionApplicant.Stage.ACCEPTED,
        )
        classroom = Classroom.objects.filter(
            campus=self.paynesville,
            grade_level=self.grade_12,
            academic_year=self.year,
        ).first()
        self.assertIsNotNone(classroom)

        res = self.client.post(
            f"{ADMISSIONS_URL}{app.pk}/enroll/",
            data={
                "classroom_id": str(classroom.pk),
                "relationship": "mother",
            },
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body["stage"], "enrolled")
        summary = body["enrollment_summary"]
        self.assertIsNotNone(summary)
        self.assertTrue(summary["student_code"].startswith("GI-"))

        student = Student.objects.get(pk=summary["student_id"])
        self.assertEqual(student.current_classroom_id, classroom.pk)
        self.assertEqual(student.campus_id, self.paynesville.pk)
        self.assertTrue(student.is_waec_candidate)

        link = StudentGuardianLink.objects.get(student=student)
        self.assertEqual(link.guardian.full_name, "Grace Freeman")
        self.assertEqual(link.guardian.phone, "+231886112233")
        self.assertEqual(link.relationship, "mother")
        self.assertTrue(link.is_primary)
        self.assertTrue(link.is_financial_responsible)

        invoice = StudentInvoice.objects.get(student=student)
        # Senior High default: 235,000 + 20,000 = 255,000
        self.assertEqual(invoice.total_lrd, Decimal("255000.00"))
        self.assertEqual(invoice.balance_lrd, Decimal("255000.00"))
        self.assertEqual(invoice.status, StudentInvoice.Status.OPEN)
        self.assertEqual(invoice.fx_rate_snapshot, self.config.lrd_per_usd)

        audit = AuditEvent.objects.filter(
            module="admissions",
            entity_id=str(app.pk),
            action="enrolled",
        ).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.after_json["student_code"], student.student_code)

        # Repeat enroll fails cleanly with 400 and creates no duplicates
        student_count = Student.objects.count()
        invoice_count = StudentInvoice.objects.count()
        res_repeat = self.client.post(
            f"{ADMISSIONS_URL}{app.pk}/enroll/",
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(res_repeat.status_code, 400)
        self.assertEqual(res_repeat.json()["code"], "already_enrolled")
        self.assertEqual(Student.objects.count(), student_count)
        self.assertEqual(StudentInvoice.objects.count(), invoice_count)

        # Deleting an enrolled applicant also fails cleanly with 400
        res_del = self.client.delete(
            f"{ADMISSIONS_URL}{app.pk}/", **_auth(self.principal, "principal")
        )
        self.assertEqual(res_del.status_code, 400)

    def test_guardian_phone_match_reuse_and_stage_to_enrolled(self):
        existing_guardian = GuardianProfile.objects.create(
            full_name="Existing Family Guardian",
            phone="+231770998877",
            status=GuardianProfile.Status.ACTIVE,
        )
        app = self._create_applicant(
            full_name="Helena Johnson",
            guardian_name="Existing Family Guardian",
            guardian_phone="+231770998877",
            stage=AdmissionApplicant.Stage.ACCEPTED,
        )

        # Moving stage to enrolled via /stage/ triggers atomic enrollment
        res = self.client.post(
            f"{ADMISSIONS_URL}{app.pk}/stage/",
            data={"stage": "enrolled"},
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res.status_code, 200, res.content)
        student_id = res.json()["converted_student_id"]
        link = StudentGuardianLink.objects.get(student_id=student_id)
        self.assertEqual(link.guardian_id, existing_guardian.pk)

    def test_missing_classroom_rolls_back_atomically(self):
        # Sinkor does not serve Nursery, so no Nursery classroom exists at Sinkor
        app = self._create_applicant(
            full_name="Rollback Child",
            target_campus=self.sinkor,
            target_grade=self.nursery,
            stage=AdmissionApplicant.Stage.ACCEPTED,
        )
        students_before = Student.objects.count()
        guardians_before = GuardianProfile.objects.count()
        invoices_before = StudentInvoice.objects.count()

        res = self.client.post(
            f"{ADMISSIONS_URL}{app.pk}/enroll/",
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "no_classroom")
        self.assertEqual(Student.objects.count(), students_before)
        self.assertEqual(GuardianProfile.objects.count(), guardians_before)
        self.assertEqual(StudentInvoice.objects.count(), invoices_before)
        app.refresh_from_db()
        self.assertEqual(app.stage, AdmissionApplicant.Stage.ACCEPTED)
        self.assertIsNone(app.converted_student_id)

    def test_global_search_includes_applicants_for_authorized_roles(self):
        app = self._create_applicant(full_name="UniqueApplicantZeta")
        res = self.client.get(
            f"{SEARCH_URL}?q=UniqueApplicantZeta",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res.status_code, 200)
        hits = res.json()["results"]
        self.assertTrue(
            any(h["type"] == "applicant" and h["id"] == str(app.pk) for h in hits)
        )

        # Teacher does not see applicant hits in search
        res_teacher = self.client.get(
            f"{SEARCH_URL}?q=UniqueApplicantZeta",
            **_auth(self.teacher, "teacher"),
        )
        self.assertEqual(res_teacher.status_code, 200)
        self.assertFalse(
            any(h["type"] == "applicant" for h in res_teacher.json()["results"])
        )
