"""Security and functional tests for the Parent/Guardian self-service portal."""

import uuid
from datetime import date, time
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AcademicYear,
    AttendanceRecord,
    AttendanceSession,
    BusRoute,
    BusStop,
    Campus,
    Classroom,
    ClassSubjectAssignment,
    Division,
    ExamClearance,
    GradeEntry,
    GradeLevel,
    GuardianProfile,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    MarkingPeriod,
    ParentInquiry,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentBusAssignment,
    StudentGuardianLink,
    StudentInvoice,
    Subject,
    SubjectSummary,
    TermSummary,
    TimetableSlot,
    WaecCandidate,
)


def _user(email, role, name="User"):
    user = User.objects.create_user(
        email,
        "Correct-horse-battery-9",
        app_scope=User.AppScope.DEMO,
        display_name=name,
        is_active=True,
    )
    RoleMembership.objects.create(user=user, role=role)
    return user


class ParentPortalTests(TestCase):
    def setUp(self):
        self.principal = _user("principal@gojo.test", RoleMembership.Role.PRINCIPAL, "Satoru Gojo")
        self.registrar = _user("registrar@gojo.test", RoleMembership.Role.REGISTRAR, "Beatrice Toe")
        self.bursar = _user("bursar@gojo.test", RoleMembership.Role.BUSINESS_MANAGER, "Joseph Freeman")
        self.teacher = _user("teacher@gojo.test", RoleMembership.Role.TEACHER, "Grace Johnson")
        self.parent_a_user = _user("parent.a@gojo.test", RoleMembership.Role.PARENT, "Korto Flomo")
        self.parent_b_user = _user("parent.b@gojo.test", RoleMembership.Role.PARENT, "Moses Kollie")
        self.student_user = _user("student.a@gojo.test", RoleMembership.Role.STUDENT, "Satta Kamara")

        self.campus, _ = Campus.objects.get_or_create(
            code="sinkor",
            defaults={"name": "Sinkor Main"},
        )
        self.division, _ = Division.objects.get_or_create(
            code="senior-high",
            defaults={"name": "Senior High", "sort_order": 3},
        )
        self.grade12, _ = GradeLevel.objects.get_or_create(
            name="Grade 12",
            defaults={"division": self.division, "sort_order": 12},
        )
        self.year, _ = AcademicYear.objects.get_or_create(
            label="2026-2027",
            defaults={"is_current": True},
        )
        self.mp1, _ = MarkingPeriod.objects.get_or_create(
            academic_year=self.year,
            code=MarkingPeriod.Code.P1,
            defaults={"semester": 1, "is_locked": True},
        )
        self.config, _ = SchoolConfig.objects.get_or_create(
            singleton=True,
            defaults={
                "school_name": "Gojo Institute",
                "lrd_per_usd": Decimal("192.00"),
                "pass_threshold": Decimal("70.00"),
                "honor_roll_threshold": Decimal("85.00"),
                "marking_period_weight": Decimal("70.00"),
                "semester_exam_weight": Decimal("30.00"),
                "academic_year": self.year,
                "active_marking_period": self.mp1,
                "hold_blocks_portal_report_card": False,
            },
        )
        self.config.academic_year = self.year
        self.config.active_marking_period = self.mp1
        self.config.hold_blocks_portal_report_card = False
        self.config.save()

        self.classroom = Classroom.objects.create(
            campus=self.campus,
            academic_year=self.year,
            grade_level=self.grade12,
            section_name="A",
            homeroom_teacher=self.teacher,
            room_label="Room 12A",
            session=Classroom.Session.MORNING,
        )
        self.subject = Subject.objects.create(
            code="MATH12",
            name="Mathematics",
            division=self.division,
            sort_order=1,
        )
        ClassSubjectAssignment.objects.create(
            classroom=self.classroom,
            subject=self.subject,
            teacher=self.teacher,
        )
        TimetableSlot.objects.create(
            classroom=self.classroom,
            day_of_week=1,
            period_number=1,
            subject=self.subject,
            teacher=self.teacher,
        )

        self.guardian_a = GuardianProfile.objects.create(
            user=self.parent_a_user,
            full_name="Korto Flomo",
            phone="+231775550101",
            email="parent.a@gojo.test",
            sms_consent=False,
            email_consent=True,
        )
        self.guardian_b = GuardianProfile.objects.create(
            user=self.parent_b_user,
            full_name="Moses Kollie",
            phone="+231775550202",
            email="parent.b@gojo.test",
            sms_consent=True,
            email_consent=True,
        )

        self.child_a = Student.objects.create(
            student_code="GI-2026-0101",
            user=self.student_user,
            full_name="Satta Kamara",
            campus=self.campus,
            current_classroom=self.classroom,
            date_of_birth=date(2009, 4, 12),
            gender=Student.Gender.FEMALE,
            is_waec_candidate=True,
            attendance_pct=Decimal("94.5"),
            yearly_attendance_pct=Decimal("95.0"),
        )
        self.child_b = Student.objects.create(
            student_code="GI-2026-0202",
            full_name="Ezekiel Kollie",
            campus=self.campus,
            current_classroom=self.classroom,
            date_of_birth=date(2009, 7, 22),
            gender=Student.Gender.MALE,
        )
        StudentGuardianLink.objects.create(
            student=self.child_a,
            guardian=self.guardian_a,
            relationship=StudentGuardianLink.Relationship.MOTHER,
            is_primary=True,
            is_financial_responsible=True,
        )
        StudentGuardianLink.objects.create(
            student=self.child_b,
            guardian=self.guardian_b,
            relationship=StudentGuardianLink.Relationship.FATHER,
            is_primary=True,
            is_financial_responsible=True,
        )

        session = AttendanceSession.objects.create(
            classroom=self.classroom,
            date=date(2026, 12, 10),
            taken_by=self.teacher,
        )
        AttendanceRecord.objects.create(
            session=session,
            student=self.child_a,
            status=AttendanceRecord.Status.PRESENT,
        )
        GradeEntry.objects.create(
            student=self.child_a,
            classroom=self.classroom,
            subject=self.subject,
            marking_period=self.mp1,
            score=Decimal("88.00"),
            teacher_remark="Strong participation",
        )
        SubjectSummary.objects.create(
            student=self.child_a,
            classroom=self.classroom,
            subject=self.subject,
            sem1_avg=Decimal("88.00"),
            yearly_avg=Decimal("88.00"),
            rank=1,
            standing=SubjectSummary.Standing.HONOR_ROLL,
        )
        TermSummary.objects.create(
            student=self.child_a,
            classroom=self.classroom,
            sem1_avg=Decimal("88.00"),
            yearly_avg=Decimal("88.00"),
            rank=1,
            standing=TermSummary.Standing.HONOR_ROLL,
        )
        WaecCandidate.objects.create(
            student=self.child_a,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            candidate_number="WASSCE-2026-0101",
            registered_subjects=["Mathematics", "English"],
            lab_practical_complete=True,
            mock_avg=Decimal("84.0"),
            exam_fee_status=WaecCandidate.FeeStatus.PAID,
            documents_complete=True,
            readiness_status=WaecCandidate.Readiness.READY,
        )

        self.invoice_a = StudentInvoice.objects.create(
            invoice_number="INV-2026-0101",
            student=self.child_a,
            academic_year=self.year,
            total_lrd=Decimal("48000.00"),
            paid_lrd=Decimal("48000.00"),
            balance_lrd=Decimal("0.00"),
            status=StudentInvoice.Status.PAID,
        )
        self.receipt_a = PaymentReceipt.objects.create(
            receipt_number="REC-2026-0101",
            invoice=self.invoice_a,
            method=PaymentReceipt.Method.LONESTAR_MTN_MOMO,
            tendered_currency=PaymentReceipt.Currency.LRD,
            tendered_amount=Decimal("48000.00"),
            fx_rate_lrd_per_usd=Decimal("192.00"),
            settled_amount_lrd=Decimal("48000.00"),
            recorded_by=self.bursar,
            paid_at=timezone.now(),
        )
        self.invoice_b = StudentInvoice.objects.create(
            invoice_number="INV-2026-0202",
            student=self.child_b,
            academic_year=self.year,
            total_lrd=Decimal("48000.00"),
            paid_lrd=Decimal("10000.00"),
            balance_lrd=Decimal("38000.00"),
            status=StudentInvoice.Status.PARTIAL,
        )
        self.receipt_b = PaymentReceipt.objects.create(
            receipt_number="REC-2026-0202",
            invoice=self.invoice_b,
            method=PaymentReceipt.Method.CASH,
            tendered_currency=PaymentReceipt.Currency.LRD,
            tendered_amount=Decimal("10000.00"),
            fx_rate_lrd_per_usd=Decimal("192.00"),
            settled_amount_lrd=Decimal("10000.00"),
            recorded_by=self.bursar,
            paid_at=timezone.now(),
        )
        self.clearance_a = ExamClearance.objects.create(
            student=self.child_a,
            marking_period=self.mp1,
            status=ExamClearance.Status.CLEARED,
        )

        route = BusRoute.objects.create(
            campus=self.campus,
            code="R-01",
            name="Sinkor Express",
            vehicle_plate="LB-1001",
            seat_capacity=40,
            driver_name="James Doe",
            driver_phone="+231775551111",
        )
        stop = BusStop.objects.create(
            route=route,
            order=1,
            stop_name="Congo Town Junction",
            pickup_time=time(7, 15),
            dropoff_time=time(14, 30),
        )
        StudentBusAssignment.objects.create(
            student=self.child_a,
            route=route,
            stop=stop,
            academic_year=self.year,
        )
        book = LibraryBook.objects.create(
            campus=self.campus,
            code="BK-101",
            title="Senior High Mathematics",
            author="W. Toe",
            grade_level=self.grade12,
            total_copies=5,
            available_copies=4,
        )
        LibraryLoan.objects.create(
            book=book,
            borrower_student=self.child_a,
            issued_by=self.registrar,
            due_date=date(2026, 12, 30),
            status=LibraryLoan.Status.ISSUED,
        )
        LibraryMaterial.objects.create(
            title="WASSCE Math Revision Pack",
            subject=self.subject,
            grade_level=self.grade12,
            pdf_file=SimpleUploadedFile("math-pack.pdf", b"%PDF-1.4\n%test\n"),
            original_filename="math-pack.pdf",
            file_size=14,
            uploaded_by=self.teacher,
        )

        self.inquiry_b = ParentInquiry.objects.create(
            guardian=self.guardian_b,
            student=self.child_b,
            category=ParentInquiry.Category.GENERAL,
            subject="Parent B Private Inquiry",
            body="Private message for Parent B.",
        )

    def _auth(self, user, role):
        return {"HTTP_AUTHORIZATION": bearer_for(user, role)}

    def test_cross_parent_isolation_returns_403_and_logs_audit(self):
        child_b_id = str(self.child_b.pk)
        endpoints = [
            f"/api/demo/v1/portal/parent/children/{child_b_id}/overview/",
            f"/api/demo/v1/portal/parent/children/{child_b_id}/attendance/",
            f"/api/demo/v1/portal/parent/children/{child_b_id}/grades/",
            f"/api/demo/v1/portal/parent/children/{child_b_id}/fees/",
            f"/api/demo/v1/portal/parent/children/{child_b_id}/timetable/",
            f"/api/demo/v1/portal/parent/children/{child_b_id}/transport/",
            f"/api/demo/v1/portal/parent/children/{child_b_id}/library/",
            f"/api/demo/v1/reports/student/{child_b_id}/report-card.pdf",
            f"/api/demo/v1/fees/receipts/{self.receipt_b.pk}.pdf",
            f"/api/demo/v1/portal/parent/inquiries/{self.inquiry_b.pk}/",
        ]
        for url in endpoints:
            resp = self.client.get(url, **self._auth(self.parent_a_user, "parent"))
            self.assertEqual(resp.status_code, 403, f"Expected 403 on {url}, got {resp.status_code}")

        reply_resp = self.client.post(
            f"/api/demo/v1/portal/parent/inquiries/{self.inquiry_b.pk}/replies/",
            {"body": "Trying to reply to another family's inquiry"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.parent_a_user, "parent"),
        )
        self.assertEqual(reply_resp.status_code, 403)

        self.assertTrue(
            AuditEvent.objects.filter(
                actor=self.parent_a_user,
                action="portal_access_denied",
            ).exists()
        )

        missing_id = str(uuid.uuid4())
        missing_resp = self.client.get(
            f"/api/demo/v1/portal/parent/children/{missing_id}/overview/",
            **self._auth(self.parent_a_user, "parent"),
        )
        self.assertEqual(missing_resp.status_code, 404)

    def test_non_parent_roles_blocked_from_portal_endpoints(self):
        for user, role in (
            (self.principal, "principal"),
            (self.teacher, "teacher"),
            (self.student_user, "student"),
        ):
            resp = self.client.get(
                "/api/demo/v1/portal/parent/children/",
                **self._auth(user, role),
            )
            self.assertEqual(resp.status_code, 403)

    def test_parent_portal_data_pdfs_and_hold_enforcement(self):
        auth = self._auth(self.parent_a_user, "parent")

        children_resp = self.client.get("/api/demo/v1/portal/parent/children/", **auth)
        self.assertEqual(children_resp.status_code, 200)
        children = children_resp.json()["children"]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["id"], str(self.child_a.pk))

        overview = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/overview/",
            **auth,
        )
        self.assertEqual(overview.status_code, 200)
        self.assertEqual(overview.json()["waec"]["readiness_status"], "ready")
        self.assertEqual(overview.json()["bus_assignment"]["route_code"], "R-01")
        self.assertEqual(overview.json()["library"]["active_loans"], 1)

        attendance = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/attendance/",
            **auth,
        )
        self.assertEqual(attendance.status_code, 200)
        self.assertEqual(attendance.json()["summary"]["present"], 1)

        grades = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/grades/",
            **auth,
        )
        self.assertEqual(grades.status_code, 200)
        self.assertFalse(grades.json()["report_card"]["blocked"])
        self.assertEqual(len(grades.json()["subjects"]), 1)

        fees = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/fees/",
            **auth,
        )
        self.assertEqual(fees.status_code, 200)
        self.assertEqual(len(fees.json()["receipts"]), 1)

        timetable = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/timetable/",
            **auth,
        )
        self.assertEqual(timetable.status_code, 200)
        self.assertEqual(len(timetable.json()["slots"]), 1)

        transport = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/transport/",
            **auth,
        )
        self.assertEqual(transport.status_code, 200)
        self.assertEqual(transport.json()["assignment"]["assigned_stop"]["stop_name"], "Congo Town Junction")

        library = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/library/",
            **auth,
        )
        self.assertEqual(library.status_code, 200)
        self.assertEqual(len(library.json()["loans"]), 1)
        self.assertEqual(len(library.json()["materials"]), 1)

        # Report card PDF download succeeds when cleared
        rc_pdf = self.client.get(
            f"/api/demo/v1/reports/student/{self.child_a.pk}/report-card.pdf?scope=period",
            **auth,
        )
        self.assertEqual(rc_pdf.status_code, 200)
        self.assertEqual(rc_pdf["Content-Type"], "application/pdf")

        # Fee receipt PDF download succeeds
        rec_pdf = self.client.get(
            f"/api/demo/v1/fees/receipts/{self.receipt_a.pk}.pdf",
            **auth,
        )
        self.assertEqual(rec_pdf.status_code, 200)
        self.assertEqual(rec_pdf["Content-Type"], "application/pdf")

        # Enable hold_blocks_portal_report_card + put child on Hold
        self.config.hold_blocks_portal_report_card = True
        self.config.save(update_fields=["hold_blocks_portal_report_card"])
        self.clearance_a.status = ExamClearance.Status.HOLD
        self.clearance_a.save(update_fields=["status"])

        blocked_grades = self.client.get(
            f"/api/demo/v1/portal/parent/children/{self.child_a.pk}/grades/",
            **auth,
        )
        self.assertEqual(blocked_grades.status_code, 200)
        self.assertTrue(blocked_grades.json()["report_card"]["blocked"])
        self.assertIn("Business Manager", blocked_grades.json()["report_card"]["reason"])

        blocked_pdf = self.client.get(
            f"/api/demo/v1/reports/student/{self.child_a.pk}/report-card.pdf?scope=period",
            **auth,
        )
        self.assertEqual(blocked_pdf.status_code, 403)

    def test_parent_preferences_and_portal_inquiries(self):
        auth = self._auth(self.parent_a_user, "parent")

        pref_resp = self.client.patch(
            "/api/demo/v1/portal/parent/preferences/",
            {"sms_consent": True, "whatsapp_phone": "+231775550101"},
            content_type="application/json",
            **auth,
        )
        self.assertEqual(pref_resp.status_code, 200)
        self.assertTrue(pref_resp.json()["sms_consent"])
        self.guardian_a.refresh_from_db()
        self.assertTrue(self.guardian_a.sms_consent)

        created = self.client.post(
            "/api/demo/v1/portal/parent/inquiries/",
            {
                "student_id": str(self.child_a.pk),
                "category": "fees_clearance",
                "subject": "Check Hold Status",
                "message": "Please review my latest payment receipt.",
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **auth,
        )
        self.assertEqual(created.status_code, 201, created.content)
        inq_id = created.json()["id"]

        # Staff replies via triage endpoint and syncs staff_reply + replied_by
        patch_resp = self.client.patch(
            f"/api/demo/v1/inquiries/{inq_id}/",
            {"status": "resolved", "staff_reply": "Clearance has been updated."},
            content_type="application/json",
            **self._auth(self.bursar, "business_manager"),
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.content)
        data = patch_resp.json()
        self.assertEqual(data["status"], "resolved")
        self.assertEqual(data["staff_reply"], "Clearance has been updated.")
        self.assertEqual(data["replied_by_id"], str(self.bursar.pk))

        # Parent sees the updated thread in portal inquiries
        detail = self.client.get(f"/api/demo/v1/portal/parent/inquiries/{inq_id}/", **auth)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["staff_reply"], "Clearance has been updated.")
        self.assertEqual(len(detail.json()["replies"]), 1)
