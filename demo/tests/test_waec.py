"""WAEC / WASSCE & LJHSCE readiness tracker API, permission, and sync tests."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AcademicYear,
    Campus,
    ClassSubjectAssignment,
    Classroom,
    GuardianProfile,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
    Subject,
    TermSummary,
    WaecCandidate,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile
from demo.service.waec_service import apply_readiness, sync_fee_status

WAEC_LIST = "/api/demo/v1/waec/candidates/"
WAEC_SYNC = "/api/demo/v1/waec/candidates/sync/"
GRADE_SHEET = "/api/demo/v1/grades/sheet/"
SETTINGS = "/api/demo/v1/settings/"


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
    MEDIA_ROOT="/tmp/gojo-test-media-waec",
    CELERY_BROKER_URL="",
    REDIS_URL="",
    STORAGES={
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {
                "location": "/tmp/gojo-test-media-waec",
                "base_url": "/media/",
            },
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    },
)
class WaecTrackerTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.config = SchoolConfig.objects.select_related("academic_year").get()
        self.year = self.config.academic_year
        self.sinkor = Campus.objects.get(code="sinkor")
        self.paynesville = Campus.objects.get(code="paynesville")

        self.principal = _person("principal.waec@gojo.test", "principal")
        self.vp_inst = _person("vp.inst.waec@gojo.test", "vice_principal_instruction")
        self.bursar = _person("bursar.waec@gojo.test", "business_manager")
        self.vp_admin = _person("vp.admin.waec@gojo.test", "vice_principal_administration")
        self.support = _person("support.waec@gojo.test", "support_staff")
        self.teacher = _person("teacher.waec@gojo.test", "teacher")
        self.parent_user = _person("parent.waec@gojo.test", "parent")
        self.student_user = _person("student.waec@gojo.test", "student")

        self.g9_room = Classroom.objects.filter(
            grade_level__name="Grade 9",
        ).order_by("campus__code", "section_name").first()
        self.g12_room = Classroom.objects.filter(
            grade_level__name="Grade 12",
        ).order_by("campus__code", "section_name").first()
        self.g8_room = Classroom.objects.filter(
            grade_level__name="Grade 8",
        ).order_by("campus__code", "section_name").first()
        self.math = Subject.objects.get(code="mathematics")
        self.english = Subject.objects.get(code="english-language")
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.g12_room,
            subject=self.math,
            defaults={"teacher": self.teacher},
        )
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.g12_room,
            subject=self.english,
            defaults={"teacher": self.teacher},
        )
        self.g12_room.homeroom_teacher = self.teacher
        self.g12_room.save(update_fields=["homeroom_teacher"])

        self.g9_student = Student.objects.create(
            student_code="GOJO-W-001",
            full_name="Korpo Flomo",
            campus=self.g9_room.campus,
            current_classroom=self.g9_room,
            date_of_birth="2010-05-01",
            status=Student.Status.ACTIVE,
        )
        self.g12_student = Student.objects.create(
            student_code="GOJO-W-002",
            full_name="Fatu Kollie",
            campus=self.g12_room.campus,
            current_classroom=self.g12_room,
            date_of_birth="2007-05-01",
            status=Student.Status.ACTIVE,
            user=self.student_user,
        )
        self.g8_student = Student.objects.create(
            student_code="GOJO-W-003",
            full_name="Moses Tarnue",
            campus=self.g8_room.campus,
            current_classroom=self.g8_room,
            date_of_birth="2011-05-01",
            status=Student.Status.ACTIVE,
        )
        self.withdrawn_g12 = Student.objects.create(
            student_code="GOJO-W-004",
            full_name="Withdrawn Candidate",
            campus=self.g12_room.campus,
            current_classroom=self.g12_room,
            date_of_birth="2007-08-01",
            status=Student.Status.WITHDRAWN,
        )

        guardian = GuardianProfile.objects.create(
            full_name="Helena Flomo",
            phone="+231770001122",
            user=self.parent_user,
        )
        StudentGuardianLink.objects.create(
            student=self.g9_student,
            guardian=guardian,
            relationship="Mother",
            is_primary=True,
        )

        StudentInvoice.objects.create(
            invoice_number="INV-WAEC-001",
            student=self.g12_student,
            academic_year=self.year,
            total_lrd=Decimal("100000.00"),
            paid_lrd=Decimal("100000.00"),
            balance_lrd=Decimal("0.00"),
            status=StudentInvoice.Status.PAID,
        )
        StudentInvoice.objects.create(
            invoice_number="INV-WAEC-002",
            student=self.g9_student,
            academic_year=self.year,
            total_lrd=Decimal("80000.00"),
            paid_lrd=Decimal("40000.00"),
            balance_lrd=Decimal("40000.00"),
            status=StudentInvoice.Status.PARTIAL,
        )

        TermSummary.objects.create(
            student=self.g12_student,
            classroom=self.g12_room,
            yearly_avg=Decimal("82.50"),
        )

    def test_sync_creates_g9_g12_candidates_idempotently_with_subjects_and_fees(self):
        withdrawn_row = WaecCandidate.objects.create(
            student=self.withdrawn_g12,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
        )

        response = self.client.post(
            WAEC_SYNC,
            data={},
            content_type="application/json",
            **_auth(self.vp_inst, "vice_principal_instruction"),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["created"], 2)
        self.assertEqual(body["updated"], 0)

        g12_cand = WaecCandidate.objects.get(student=self.g12_student, academic_year=self.year)
        g9_cand = WaecCandidate.objects.get(student=self.g9_student, academic_year=self.year)
        self.assertEqual(g12_cand.exam_level, WaecCandidate.ExamLevel.WASSCE_G12)
        self.assertEqual(g12_cand.exam_fee_status, WaecCandidate.FeeStatus.PAID)
        self.assertEqual(sorted(g12_cand.registered_subjects), ["English Language", "Mathematics"])
        self.assertEqual(g9_cand.exam_level, WaecCandidate.ExamLevel.LJHSCE_G9)
        self.assertEqual(g9_cand.exam_fee_status, WaecCandidate.FeeStatus.PARTIAL)
        self.assertFalse(
            WaecCandidate.objects.filter(student=self.g8_student).exists()
        )
        # Withdrawn historical record is preserved (not deleted)
        self.assertTrue(WaecCandidate.objects.filter(pk=withdrawn_row.pk).exists())

        # Re-running sync is idempotent
        second = self.client.post(
            WAEC_SYNC,
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["created"], 0)

        self.assertTrue(
            AuditEvent.objects.filter(module="waec", action="sync").exists()
        )

    def test_readiness_precedence_and_track_specific_lab_rules(self):
        # Grade 12: failing academics + unpaid fee => AT_RISK (academic priority)
        g12_cand = WaecCandidate.objects.create(
            student=self.g12_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            mock_avg=Decimal("65.0"),
            lab_practical_complete=False,
            documents_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
        )
        apply_readiness(g12_cand)
        g12_cand.save()
        self.assertEqual(g12_cand.readiness_status, WaecCandidate.Readiness.AT_RISK)

        # Fix mock & lab, still unpaid => FEE_PENDING
        resp = self.client.patch(
            f"{WAEC_LIST}{g12_cand.pk}/",
            data={"mock_avg": "75.0", "lab_practical_complete": True},
            content_type="application/json",
            **_auth(self.vp_inst, "vice_principal_instruction"),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["readiness_status"], WaecCandidate.Readiness.FEE_PENDING)

        # Business Manager marks fee PAID => READY
        resp2 = self.client.patch(
            f"{WAEC_LIST}{g12_cand.pk}/",
            data={"exam_fee_status": "paid"},
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["readiness_status"], WaecCandidate.Readiness.READY)

        # Grade 9 LJHSCE: lab_practical_complete=False does NOT block READY
        g9_cand = WaecCandidate.objects.create(
            student=self.g9_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.LJHSCE_G9,
            mock_avg=Decimal("74.0"),
            lab_practical_complete=False,
            documents_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.PAID,
        )
        apply_readiness(g9_cand)
        g9_cand.save()
        self.assertEqual(g9_cand.readiness_status, WaecCandidate.Readiness.READY)

        # Raising SchoolConfig.pass_threshold above 74 recomputes g9_cand to AT_RISK
        settings_resp = self.client.patch(
            SETTINGS,
            data={"pass_threshold": "76.00"},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(settings_resp.status_code, 200)
        g9_cand.refresh_from_db()
        self.assertEqual(g9_cand.readiness_status, WaecCandidate.Readiness.AT_RISK)

    def test_role_permissions_and_field_enforcement(self):
        cand = WaecCandidate.objects.create(
            student=self.g12_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            mock_avg=Decimal("78.0"),
            lab_practical_complete=True,
            documents_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
        )
        apply_readiness(cand)
        cand.save()

        # Business Manager: can list, sees balance_lrd, does NOT see gradebook_yearly_avg
        bm_list = self.client.get(WAEC_LIST, **_auth(self.bursar, "business_manager"))
        self.assertEqual(bm_list.status_code, 200)
        bm_row = bm_list.json()["candidates"][0]
        self.assertEqual(bm_row["balance_lrd"], 0.0)
        self.assertIsNone(bm_row["gradebook_yearly_avg"])
        self.assertTrue(bm_list.json()["permissions"]["can_edit_fee"])
        self.assertFalse(bm_list.json()["permissions"]["can_edit_academic"])

        # Business Manager cannot edit academic fields, sync, or read gradebook
        self.assertEqual(
            self.client.patch(
                f"{WAEC_LIST}{cand.pk}/",
                data={"mock_avg": "90.0"},
                content_type="application/json",
                **_auth(self.bursar, "business_manager"),
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                WAEC_SYNC,
                data={},
                content_type="application/json",
                **_auth(self.bursar, "business_manager"),
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(GRADE_SHEET, **_auth(self.bursar, "business_manager")).status_code,
            403,
        )

        # VP for Instruction: sees gradebook_yearly_avg, NOT balance_lrd, cannot edit fee
        vp_list = self.client.get(WAEC_LIST, **_auth(self.vp_inst, "vice_principal_instruction"))
        self.assertEqual(vp_list.status_code, 200)
        vp_row = vp_list.json()["candidates"][0]
        self.assertEqual(vp_row["gradebook_yearly_avg"], 82.5)
        self.assertIsNone(vp_row["balance_lrd"])
        self.assertEqual(
            self.client.patch(
                f"{WAEC_LIST}{cand.pk}/",
                data={"exam_fee_status": "paid"},
                content_type="application/json",
                **_auth(self.vp_inst, "vice_principal_instruction"),
            ).status_code,
            403,
        )

        # Teacher, Parent, Student: scoped read only, 403 on write
        g9_cand = WaecCandidate.objects.create(
            student=self.g9_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.LJHSCE_G9,
        )
        apply_readiness(g9_cand)
        g9_cand.save()

        teacher_list = self.client.get(WAEC_LIST, **_auth(self.teacher, "teacher"))
        self.assertEqual(teacher_list.status_code, 200)
        self.assertEqual(
            [row["student_id"] for row in teacher_list.json()["candidates"]],
            [str(self.g12_student.pk)],
        )

        parent_list = self.client.get(WAEC_LIST, **_auth(self.parent_user, "parent"))
        self.assertEqual(parent_list.status_code, 200)
        self.assertEqual(
            [row["student_id"] for row in parent_list.json()["candidates"]],
            [str(self.g9_student.pk)],
        )

        student_list = self.client.get(WAEC_LIST, **_auth(self.student_user, "student"))
        self.assertEqual(student_list.status_code, 200)
        self.assertEqual(
            [row["student_id"] for row in student_list.json()["candidates"]],
            [str(self.g12_student.pk)],
        )

        self.assertEqual(
            self.client.patch(
                f"{WAEC_LIST}{cand.pk}/",
                data={"notes": "Nope"},
                content_type="application/json",
                **_auth(self.teacher, "teacher"),
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(WAEC_LIST, **_auth(self.vp_admin, "vice_principal_administration")).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(WAEC_LIST, **_auth(self.support, "support_staff")).status_code,
            403,
        )

    def test_filters_attention_campus_level_search_and_multi_year_uniqueness(self):
        cand_g12 = WaecCandidate.objects.create(
            student=self.g12_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            candidate_number="WASSCE-26-001",
            mock_avg=Decimal("85.0"),
            lab_practical_complete=True,
            documents_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.PAID,
        )
        apply_readiness(cand_g12)
        cand_g12.save()

        cand_g9 = WaecCandidate.objects.create(
            student=self.g9_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.LJHSCE_G9,
            candidate_number="LJHSCE-26-009",
            mock_avg=Decimal("78.0"),
            documents_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
        )
        apply_readiness(cand_g9)
        cand_g9.save()

        # Attention filter excludes Ready candidates
        attn = self.client.get(
            f"{WAEC_LIST}?readiness=attention",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(attn.status_code, 200)
        self.assertEqual(attn.json()["summary"]["total"], 2)
        self.assertEqual(attn.json()["summary"]["ready"], 1)
        self.assertEqual(attn.json()["summary"]["attention"], 1)
        self.assertEqual(
            [row["id"] for row in attn.json()["candidates"]],
            [str(cand_g9.pk)],
        )

        # Campus + search filter
        by_campus = self.client.get(
            f"{WAEC_LIST}?campus_id={self.g12_room.campus_id}&search=WASSCE-26",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(by_campus.status_code, 200)
        self.assertEqual([row["id"] for row in by_campus.json()["candidates"]], [str(cand_g12.pk)])

        # Multi-year: same student can have a candidate row in a new academic year
        next_year = AcademicYear.objects.create(label="2027/2028", is_current=False)
        WaecCandidate.objects.create(
            student=self.g9_student,
            academic_year=next_year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                WaecCandidate.objects.create(
                    student=self.g9_student,
                    academic_year=self.year,
                    exam_level=WaecCandidate.ExamLevel.LJHSCE_G9,
                )

        # sync_fee_status hook updates readiness
        sync_fee_status(self.g9_student, WaecCandidate.FeeStatus.PAID, academic_year=self.year, actor=self.principal)
        cand_g9.refresh_from_db()
        self.assertEqual(cand_g9.readiness_status, WaecCandidate.Readiness.READY)

    def test_waec_pagination_and_q_search(self):
        WaecCandidate.objects.create(
            student=self.g12_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            candidate_number="WASSCE-26-101",
            mock_avg=Decimal("82.0"),
            documents_complete=True,
            lab_practical_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.PAID,
        )
        WaecCandidate.objects.create(
            student=self.g9_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.LJHSCE_G9,
            candidate_number="LJHSCE-26-102",
            mock_avg=Decimal("78.0"),
            documents_complete=True,
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
        )

        p1 = self.client.get(
            f"{WAEC_LIST}?page=1&page_size=1",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(p1.status_code, 200)
        self.assertEqual(p1.json()["pagination"], {"page": 1, "page_size": 1, "total": 2, "total_pages": 2})
        self.assertEqual(len(p1.json()["candidates"]), 1)

        p2 = self.client.get(
            f"{WAEC_LIST}?page=2&page_size=1",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(p2.status_code, 200)
        self.assertEqual(p2.json()["pagination"]["page"], 2)
        self.assertNotEqual(p1.json()["candidates"][0]["id"], p2.json()["candidates"][0]["id"])

        by_q = self.client.get(
            f"{WAEC_LIST}?q=LJHSCE-26-102&page=1&page_size=50",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(by_q.status_code, 200)
        self.assertEqual(by_q.json()["pagination"]["total"], 1)
        self.assertEqual(by_q.json()["candidates"][0]["candidate_number"], "LJHSCE-26-102")
