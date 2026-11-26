"""Dashboard analytics and global search."""

from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from core.models import RoleMembership, User
from core.service.audit_service import write_audit_event
from core.tests.support import bearer_for
from demo.models import (
    AttendanceRecord,
    AttendanceSession,
    Campus,
    Classroom,
    GradeLevel,
    LibraryBook,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentInvoice,
    Subject,
    TimetableSlot,
    WaecCandidate,
)
from demo.service.school_service import ensure_school_profile
from demo.service.waec_service import apply_readiness

DASHBOARD = "/api/demo/v1/dashboard/"
SEARCH = "/api/demo/v1/search/"


def _person(email, role):
    user = User.objects.create_user(
        email,
        "password-123",
        app_scope=User.AppScope.DEMO,
        display_name=email,
    )
    RoleMembership.objects.create(user=user, role=role)
    return user


class DashboardSearchTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        config = SchoolConfig.objects.select_related(
            "academic_year",
            "active_marking_period",
        ).first()
        self.campus = Campus.objects.get(code="sinkor")
        self.year = config.academic_year
        self.fx = config.lrd_per_usd
        grade = GradeLevel.objects.get(name="Grade 12")
        self.principal = _person("principal.dash@gojo.test", RoleMembership.Role.PRINCIPAL)
        self.teacher = _person("teacher.dash@gojo.test", RoleMembership.Role.TEACHER)
        self.classroom = Classroom.objects.create(
            campus=self.campus,
            academic_year=self.year,
            grade_level=grade,
            section_name="DashA",
            room_label="12DA",
            homeroom_teacher=self.teacher,
        )
        other = Classroom.objects.create(
            campus=self.campus,
            academic_year=self.year,
            grade_level=grade,
            section_name="DashB",
            room_label="12DB",
        )
        self.student = Student.objects.create(
            student_code="GI-2026-9001",
            full_name="Princess Dash",
            campus=self.campus,
            current_classroom=self.classroom,
            status=Student.Status.ACTIVE,
            is_waec_candidate=True,
            date_of_birth=timezone.localdate().replace(year=2008),
            gender=Student.Gender.FEMALE,
            catchment_zone="Sinkor & Central",
        )
        Student.objects.create(
            student_code="GI-2026-9002",
            full_name="Other Classmate",
            campus=self.campus,
            current_classroom=other,
            status=Student.Status.ACTIVE,
            date_of_birth=timezone.localdate().replace(year=2008),
            gender=Student.Gender.MALE,
            catchment_zone="Paynesville & ELWA",
        )
        today = timezone.localdate()
        session = AttendanceSession.objects.create(
            classroom=self.classroom,
            date=today,
            locked_at=timezone.now(),
            taken_by=self.teacher,
        )
        AttendanceRecord.objects.create(
            session=session,
            student=self.student,
            status=AttendanceRecord.Status.PRESENT,
        )
        invoice = StudentInvoice.objects.create(
            invoice_number="INV-TEST-00001",
            student=self.student,
            academic_year=self.year,
            total_lrd=Decimal("192000.00"),
            paid_lrd=Decimal("192000.00"),
            balance_lrd=Decimal("0"),
            status=StudentInvoice.Status.PAID,
            fx_rate_snapshot=self.fx,
        )
        PaymentReceipt.objects.create(
            receipt_number="RCP-TEST-00001",
            invoice=invoice,
            method=PaymentReceipt.Method.LONESTAR_MTN_MOMO,
            tendered_currency=PaymentReceipt.Currency.LRD,
            tendered_amount=Decimal("192000.00"),
            fx_rate_lrd_per_usd=self.fx,
            settled_amount_lrd=Decimal("192000.00"),
            status=PaymentReceipt.Status.CONFIRMED,
            paid_at=timezone.now(),
        )
        candidate = WaecCandidate(
            student=self.student,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            candidate_number="WAEC-TEST-1",
            lab_practical_complete=True,
            mock_avg=Decimal("88.0"),
            exam_fee_status=WaecCandidate.FeeStatus.UNPAID,
            documents_complete=True,
        )
        apply_readiness(candidate)
        candidate.save()
        LibraryBook.objects.create(
            campus=self.campus,
            code="ENG-TEST",
            title="Dash English",
            author="MoE",
            total_copies=2,
            available_copies=2,
        )
        write_audit_event(
            actor=self.principal,
            role="principal",
            app_scope="demo",
            module="students",
            entity_type="student",
            action="Seeded dashboard test",
            headline="Dash Principal seeded dashboard test",
        )
        subject = Subject.objects.first()
        if subject is None:
            subject = Subject.objects.create(code="eng-dash", name="English Dash", is_core=True)
        TimetableSlot.objects.create(
            classroom=self.classroom,
            day_of_week=TimetableSlot.Day.MONDAY,
            period_number=1,
            subject=subject,
            teacher=self.teacher,
        )

    def _auth(self, user, role):
        return {"HTTP_AUTHORIZATION": bearer_for(user, role)}

    def test_principal_dashboard_live_metrics(self):
        response = self.client.get(
            DASHBOARD,
            **self._auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertGreaterEqual(body["kpis"]["enrollment"]["total"], 1)
        self.assertEqual(body["kpis"]["attendance_today"]["present"], 1)
        self.assertIsNotNone(body["kpis"]["tuition"])
        self.assertGreater(body["kpis"]["tuition"]["collected_lrd"], 0)
        self.assertTrue(body["cashflow"]["month"]["total_lrd"] > 0)
        self.assertTrue(any(z["name"] == "Sinkor & Central" for z in body["catchment"]))
        self.assertTrue(body["alerts"]["waec_unpaid"])
        self.assertIsNotNone(body["audit_headline"])

    def test_teacher_hides_finance_and_search_scope(self):
        dash = self.client.get(
            DASHBOARD,
            **self._auth(self.teacher, RoleMembership.Role.TEACHER),
        )
        self.assertEqual(dash.status_code, 200, dash.content)
        self.assertIsNone(dash.json()["kpis"]["tuition"])
        self.assertIsNone(dash.json()["cashflow"])
        own = self.client.get(
            SEARCH,
            {"q": "Princess"},
            **self._auth(self.teacher, RoleMembership.Role.TEACHER),
        )
        self.assertEqual(own.status_code, 200)
        self.assertTrue(any(row["type"] == "student" for row in own.json()["results"]))
        other = self.client.get(
            SEARCH,
            {"q": "Other Classmate"},
            **self._auth(self.teacher, RoleMembership.Role.TEACHER),
        )
        self.assertEqual(other.status_code, 200)
        self.assertFalse(any(row["type"] == "student" for row in other.json()["results"]))
        receipt = self.client.get(
            SEARCH,
            {"q": "RCP-TEST"},
            **self._auth(self.teacher, RoleMembership.Role.TEACHER),
        )
        self.assertFalse(any(row["type"] == "receipt" for row in receipt.json()["results"]))

    def test_catchment_filter(self):
        response = self.client.get(
            "/api/demo/v1/students/",
            {"catchment": "Sinkor & Central"},
            **self._auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()["results"]
        self.assertTrue(rows)
        self.assertTrue(all(row["catchment_zone"] == "Sinkor & Central" for row in rows))
