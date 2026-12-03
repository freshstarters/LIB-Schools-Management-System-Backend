"""Business Manager finance engine, LRD/USD receipts, voids, and exam clearance tests."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AdmissionApplicant,
    Campus,
    Classroom,
    Division,
    ExamClearance,
    FeeSchedule,
    GradeLevel,
    GuardianProfile,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
    WaecCandidate,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

BASE = "/api/demo/v1/fees"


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
class FinanceEngineTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.config = SchoolConfig.objects.select_related(
            "academic_year", "active_marking_period"
        ).get()
        self.year = self.config.academic_year
        self.sinkor = Campus.objects.get(code="sinkor")
        self.senior_div = Division.objects.get(code="senior-high")
        self.grade_10 = GradeLevel.objects.get(name="Grade 10")
        self.grade_12 = GradeLevel.objects.get(name="Grade 12")

        self.morning_room = (
            Classroom.objects.filter(
                campus=self.sinkor,
                academic_year=self.year,
                grade_level=self.grade_10,
                session=Classroom.Session.MORNING,
            ).first()
            or Classroom.objects.create(
                campus=self.sinkor,
                academic_year=self.year,
                grade_level=self.grade_10,
                section_name="M",
                session=Classroom.Session.MORNING,
                capacity=30,
            )
        )
        self.evening_room = Classroom.objects.create(
            campus=self.sinkor,
            academic_year=self.year,
            grade_level=self.grade_10,
            section_name="E",
            session=Classroom.Session.EVENING,
            capacity=30,
        )
        self.g12_room = (
            Classroom.objects.filter(
                campus=self.sinkor,
                academic_year=self.year,
                grade_level=self.grade_12,
            ).first()
            or Classroom.objects.create(
                campus=self.sinkor,
                academic_year=self.year,
                grade_level=self.grade_12,
                section_name="A",
                session=Classroom.Session.MORNING,
                capacity=30,
            )
        )

        self.bursar = _person("bursar.fin@gojo.test", "business_manager")
        self.principal = _person("principal.fin@gojo.test", "principal")
        self.registrar = _person("registrar.fin@gojo.test", "registrar")
        self.teacher = _person("teacher.fin@gojo.test", "teacher")
        self.parent_user = _person("parent.fin@gojo.test", "parent")
        self.student_user = _person("student.fin@gojo.test", "student")

        self.morning_student = Student.objects.create(
            student_code="GJ-FIN-001",
            full_name="Morning Student",
            campus=self.sinkor,
            current_classroom=self.morning_room,
            status=Student.Status.ACTIVE,
            date_of_birth="2009-04-10",
            gender=Student.Gender.FEMALE,
        )
        self.evening_student = Student.objects.create(
            student_code="GJ-FIN-002",
            full_name="Evening Student",
            campus=self.sinkor,
            current_classroom=self.evening_room,
            status=Student.Status.ACTIVE,
            date_of_birth="2008-08-22",
            gender=Student.Gender.MALE,
        )
        self.waec_student = Student.objects.create(
            student_code="GJ-FIN-003",
            user=self.student_user,
            full_name="WAEC Senior",
            campus=self.sinkor,
            current_classroom=self.g12_room,
            status=Student.Status.ACTIVE,
            is_waec_candidate=True,
            date_of_birth="2007-02-15",
            gender=Student.Gender.FEMALE,
        )
        self.guardian = GuardianProfile.objects.create(
            user=self.parent_user,
            full_name="Parent Fin",
            phone="+231775550901",
        )
        StudentGuardianLink.objects.create(
            student=self.morning_student,
            guardian=self.guardian,
            relationship=StudentGuardianLink.Relationship.MOTHER,
            is_primary=True,
            is_financial_responsible=True,
        )

        self.morning_schedule = FeeSchedule.objects.create(
            academic_year=self.year,
            campus=self.sinkor,
            division=self.senior_div,
            session=FeeSchedule.Session.MORNING,
            tuition_lrd=Decimal("100000.00"),
            registration_id_lrd=Decimal("10000.00"),
            uniform_books_lrd=Decimal("15000.00"),
            waec_exam_lrd=Decimal("10000.00"),
            pta_activity_lrd=Decimal("5000.00"),
            lab_ict_lrd=Decimal("5000.00"),
            medical_lrd=Decimal("5000.00"),
            other_fees=[{"label": "Sports", "amount_lrd": "2000.00"}],
        )
        self.evening_schedule = FeeSchedule.objects.create(
            academic_year=self.year,
            campus=self.sinkor,
            division=self.senior_div,
            session=FeeSchedule.Session.EVENING,
            tuition_lrd=Decimal("70000.00"),
            registration_id_lrd=Decimal("8000.00"),
            uniform_books_lrd=Decimal("10000.00"),
            waec_exam_lrd=Decimal("10000.00"),
            pta_activity_lrd=Decimal("4000.00"),
            lab_ict_lrd=Decimal("4000.00"),
            medical_lrd=Decimal("4000.00"),
            other_fees=[],
        )

    def test_evening_batch_and_admissions_use_evening_amounts(self):
        resp = self.client.post(
            f"{BASE}/invoices/generate-batch/",
            data={},
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["created"], 3)

        # Idempotent second run skips existing invoices.
        resp2 = self.client.post(
            f"{BASE}/invoices/generate-batch/",
            data={},
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["created"], 0)
        self.assertEqual(resp2.json()["skipped_existing"], 3)

        morning_inv = StudentInvoice.objects.get(student=self.morning_student)
        evening_inv = StudentInvoice.objects.get(student=self.evening_student)
        self.assertEqual(morning_inv.total_lrd, Decimal("152000.00"))
        self.assertEqual(evening_inv.total_lrd, Decimal("110000.00"))
        self.assertLess(evening_inv.total_lrd, morning_inv.total_lrd)
        self.assertEqual(evening_inv.session, "evening")

        # Admissions enrollment into evening room picks evening schedule.
        applicant = AdmissionApplicant.objects.create(
            full_name="Evening Applicant",
            date_of_birth="2008-05-05",
            gender="male",
            target_campus=self.sinkor,
            target_grade=self.grade_10,
            guardian_name="Guardian Eve",
            guardian_phone="+231775550902",
            stage=AdmissionApplicant.Stage.ACCEPTED,
        )
        enroll_resp = self.client.post(
            f"/api/demo/v1/admissions/{applicant.pk}/enroll/",
            data={"classroom_id": str(self.evening_room.pk)},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(enroll_resp.status_code, 200)
        adm_inv = StudentInvoice.objects.get(
            student_id=enroll_resp.json()["converted_student_id"]
        )
        self.assertEqual(adm_inv.total_lrd, Decimal("110000.00"))
        self.assertEqual(adm_inv.fee_schedule_id, self.evening_schedule.pk)

    def test_usd_payment_preserves_fx_snapshot_and_void_reverses_all(self):
        inv = StudentInvoice.objects.create(
            invoice_number="INV-20262027-90001",
            student=self.waec_student,
            academic_year=self.year,
            total_lrd=Decimal("38400.00"),
            discount_lrd=Decimal("0.00"),
            paid_lrd=Decimal("0.00"),
            balance_lrd=Decimal("38400.00"),
            status=StudentInvoice.Status.OPEN,
        )
        waec = WaecCandidate.objects.create(
            student=self.waec_student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            documents_complete=True,
            lab_practical_complete=True,
            mock_avg=Decimal("82.0"),
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
            readiness_status=WaecCandidate.Readiness.FEE_PENDING,
        )

        # Record USD 100.00 at 1 USD = 192 LRD -> settles LRD 19,200.00 (50% -> Sem1 Cleared).
        pay_resp = self.client.post(
            f"{BASE}/payments/",
            data={
                "invoice_id": str(inv.pk),
                "method": "lonestar_mtn_momo",
                "reference_number": "MOMO-100-USD",
                "tendered_currency": "USD",
                "tendered_amount": "100.00",
                "paid_at": "2026-11-20",
            },
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(pay_resp.status_code, 201)
        rcp_data = pay_resp.json()
        self.assertTrue(rcp_data["receipt_number"].startswith("RCP-2026-"))
        self.assertEqual(rcp_data["settled_amount_lrd"], 19200.0)
        self.assertEqual(rcp_data["fx_rate_lrd_per_usd"], 192.0)

        # Change school FX rate to 195; snapshot on existing receipt stays 192 / 19200.
        self.config.lrd_per_usd = Decimal("195.00")
        self.config.save(update_fields=["lrd_per_usd"])
        receipt = PaymentReceipt.objects.get(pk=rcp_data["id"])
        self.assertEqual(receipt.fx_rate_lrd_per_usd, Decimal("192.00"))
        self.assertEqual(receipt.settled_amount_lrd, Decimal("19200.00"))

        inv.refresh_from_db()
        self.assertEqual(inv.paid_lrd, Decimal("19200.00"))
        self.assertEqual(inv.balance_lrd, Decimal("19200.00"))
        self.assertEqual(inv.status, StudentInvoice.Status.PARTIAL)

        waec.refresh_from_db()
        self.assertEqual(waec.exam_fee_status, WaecCandidate.FeeStatus.PARTIAL)

        clearance = ExamClearance.objects.get(
            student=self.waec_student, marking_period=self.config.active_marking_period
        )
        self.assertEqual(clearance.status, ExamClearance.Status.CLEARED)

        # PDF receipt endpoint returns valid PDF.
        pdf_resp = self.client.get(
            f"{BASE}/receipts/{receipt.pk}.pdf",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF"))

        # Voiding requires reason and reverses balance, clearance, WAEC status, and logs high-priority audit.
        void_resp = self.client.post(
            f"{BASE}/payments/{receipt.pk}/void/",
            data={"reason": "Duplicate MoMo transaction"},
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(void_resp.status_code, 200)
        self.assertEqual(void_resp.json()["status"], "voided")

        inv.refresh_from_db()
        self.assertEqual(inv.paid_lrd, Decimal("0.00"))
        self.assertEqual(inv.balance_lrd, Decimal("38400.00"))
        self.assertEqual(inv.status, StudentInvoice.Status.OPEN)

        clearance.refresh_from_db()
        self.assertEqual(clearance.status, ExamClearance.Status.HOLD)

        waec.refresh_from_db()
        self.assertEqual(waec.exam_fee_status, WaecCandidate.FeeStatus.UNPAID)

        audit = AuditEvent.objects.filter(
            entity_type="PaymentReceipt",
            entity_id=str(receipt.pk),
            action="receipt_voided",
        ).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.after_json.get("priority"), "high")

    def test_overpayment_guard_and_credit_opt_in(self):
        inv = StudentInvoice.objects.create(
            invoice_number="INV-20262027-90002",
            student=self.morning_student,
            academic_year=self.year,
            total_lrd=Decimal("10000.00"),
            discount_lrd=Decimal("0.00"),
            paid_lrd=Decimal("0.00"),
            balance_lrd=Decimal("10000.00"),
            status=StudentInvoice.Status.OPEN,
        )
        bad = self.client.post(
            f"{BASE}/payments/",
            data={
                "invoice_id": str(inv.pk),
                "method": "cash",
                "tendered_currency": "LRD",
                "tendered_amount": "12000.00",
            },
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(bad.status_code, 400)

        ok = self.client.post(
            f"{BASE}/payments/",
            data={
                "invoice_id": str(inv.pk),
                "method": "cash",
                "tendered_currency": "LRD",
                "tendered_amount": "12000.00",
                "allow_overpayment": True,
            },
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(ok.status_code, 201)
        inv.refresh_from_db()
        self.assertEqual(inv.balance_lrd, Decimal("0.00"))
        self.assertEqual(inv.credit_lrd, Decimal("2000.00"))
        self.assertEqual(inv.status, StudentInvoice.Status.PAID)

    def test_clearance_override_expiry_and_rbac(self):
        inv = StudentInvoice.objects.create(
            invoice_number="INV-20262027-90003",
            student=self.morning_student,
            academic_year=self.year,
            total_lrd=Decimal("50000.00"),
            discount_lrd=Decimal("0.00"),
            paid_lrd=Decimal("0.00"),
            balance_lrd=Decimal("50000.00"),
            status=StudentInvoice.Status.OPEN,
            due_date=timezone.localdate() - timedelta(days=5),
        )

        # Roles other than business_manager and principal get 403 on write endpoints.
        for user, role in (
            (self.registrar, "registrar"),
            (self.teacher, "teacher"),
            (self.parent_user, "parent"),
            (self.student_user, "student"),
        ):
            r = self.client.post(
                f"{BASE}/payments/",
                data={
                    "invoice_id": str(inv.pk),
                    "method": "cash",
                    "tendered_currency": "LRD",
                    "tendered_amount": "1000.00",
                },
                content_type="application/json",
                **_auth(user, role),
            )
            self.assertEqual(r.status_code, 403)

        # Registrar sees masked totals on invoices and 403 on payment ledger.
        reg_inv = self.client.get(f"{BASE}/invoices/", **_auth(self.registrar, "registrar"))
        self.assertEqual(reg_inv.status_code, 200)
        self.assertTrue(reg_inv.json()["financial_masked"])
        self.assertIsNone(reg_inv.json()["summary"]["total_billed_lrd"])
        self.assertEqual(reg_inv.json()["results"][0]["status"], "overdue")

        reg_pay = self.client.get(f"{BASE}/payments/", **_auth(self.registrar, "registrar"))
        self.assertEqual(reg_pay.status_code, 403)

        # Parent sees only own linked child (morning_student) and not evening_student.
        StudentInvoice.objects.create(
            invoice_number="INV-20262027-90004",
            student=self.evening_student,
            academic_year=self.year,
            total_lrd=Decimal("40000.00"),
            discount_lrd=Decimal("0.00"),
            paid_lrd=Decimal("0.00"),
            balance_lrd=Decimal("40000.00"),
            status=StudentInvoice.Status.OPEN,
        )
        par_inv = self.client.get(f"{BASE}/invoices/", **_auth(self.parent_user, "parent"))
        self.assertEqual(par_inv.status_code, 200)
        self.assertEqual(par_inv.json()["count"], 1)
        self.assertEqual(
            par_inv.json()["results"][0]["student_id"], str(self.morning_student.pk)
        )

        # Time-bound manual override + expiry evaluation.
        ovr = self.client.post(
            f"{BASE}/clearance/override/",
            data={
                "student_id": str(self.morning_student.pk),
                "status": "cleared",
                "reason": "Approved payment plan",
                "expires_at": (timezone.now() + timedelta(days=7)).isoformat(),
            },
            content_type="application/json",
            **_auth(self.bursar, "business_manager"),
        )
        self.assertEqual(ovr.status_code, 200)
        self.assertEqual(ovr.json()["status"], "cleared")

        # Expire the override in DB; effective clearance reverts to hold.
        ExamClearance.objects.filter(student=self.morning_student).update(
            expires_at=timezone.now() - timedelta(hours=1)
        )
        detail = self.client.get(
            f"{BASE}/invoices/{inv.pk}/", **_auth(self.bursar, "business_manager")
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["exam_clearance"], "hold")
