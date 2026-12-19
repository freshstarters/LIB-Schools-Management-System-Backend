"""Security and functional tests for the Student self-service portal."""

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
    Announcement,
    AttendanceRecord,
    AttendanceSession,
    BusRoute,
    BusStop,
    Campus,
    Classroom,
    ClassSubjectAssignment,
    Department,
    Division,
    ExamClearance,
    GradeEntry,
    GradeLevel,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    MarkingPeriod,
    PaymentReceipt,
    SchoolConfig,
    Student,
    StudentBusAssignment,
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


class StudentPortalTests(TestCase):
    def setUp(self):
        self.principal = _user("principal@gojo.test", RoleMembership.Role.PRINCIPAL, "Satoru Gojo")
        self.bursar = _user("bursar@gojo.test", RoleMembership.Role.BUSINESS_MANAGER, "Joseph Freeman")
        self.teacher = _user("teacher@gojo.test", RoleMembership.Role.TEACHER, "Grace Johnson")
        self.parent_user = _user("parent@gojo.test", RoleMembership.Role.PARENT, "Korto Flomo")
        self.student_a_user = _user("student.a@gojo.test", RoleMembership.Role.STUDENT, "Satta Kamara")
        self.student_b_user = _user("student.b@gojo.test", RoleMembership.Role.STUDENT, "Samuel Doe")

        self.campus_a, _ = Campus.objects.get_or_create(
            code="paynesville",
            defaults={"name": "Paynesville Campus"},
        )
        self.campus_b, _ = Campus.objects.get_or_create(
            code="sinkor",
            defaults={"name": "Sinkor Main"},
        )
        self.div_sh, _ = Division.objects.get_or_create(
            code="senior-high",
            defaults={"name": "Senior High", "sort_order": 3},
        )
        self.div_elem, _ = Division.objects.get_or_create(
            code="elementary",
            defaults={"name": "Elementary", "sort_order": 1},
        )
        self.grade12, _ = GradeLevel.objects.get_or_create(
            name="Grade 12",
            defaults={"division": self.div_sh, "sort_order": 12},
        )
        self.grade6, _ = GradeLevel.objects.get_or_create(
            name="Grade 6",
            defaults={"division": self.div_elem, "sort_order": 6},
        )
        self.dept_sci, _ = Department.objects.get_or_create(
            name="Science",
            defaults={"sort_order": 1},
        )
        self.dept_arts, _ = Department.objects.get_or_create(
            name="Arts",
            defaults={"sort_order": 2},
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
        self.mp1.is_locked = True
        self.mp1.save(update_fields=["is_locked"])

        self.mp2, _ = MarkingPeriod.objects.get_or_create(
            academic_year=self.year,
            code=MarkingPeriod.Code.P2,
            defaults={"semester": 1, "is_locked": False},
        )
        self.mp2.is_locked = False
        self.mp2.save(update_fields=["is_locked"])

        self.mp4, _ = MarkingPeriod.objects.get_or_create(
            academic_year=self.year,
            code=MarkingPeriod.Code.P4,
            defaults={"semester": 2, "is_locked": False},
        )
        self.mp4.is_locked = False
        self.mp4.save(update_fields=["is_locked"])

        self.config, _ = SchoolConfig.objects.get_or_create(
            singleton=True,
            defaults={
                "school_name": "Gojo Institute",
                "academic_year": self.year,
                "active_marking_period": self.mp1,
                "lrd_per_usd": Decimal("192.00"),
                "pass_threshold": Decimal("70.00"),
                "honor_roll_threshold": Decimal("85.00"),
                "marking_period_weight": Decimal("70.00"),
                "semester_exam_weight": Decimal("30.00"),
                "hold_blocks_portal_report_card": False,
            },
        )
        self.config.academic_year = self.year
        self.config.active_marking_period = self.mp1
        self.config.hold_blocks_portal_report_card = False
        self.config.save()

        self.class_a = Classroom.objects.create(
            academic_year=self.year,
            campus=self.campus_a,
            grade_level=self.grade12,
            department=self.dept_sci,
            section_name="A",
            session=Classroom.Session.EVENING,
            homeroom_teacher=self.teacher,
            room_label="Lab 204",
        )
        self.class_b = Classroom.objects.create(
            academic_year=self.year,
            campus=self.campus_b,
            grade_level=self.grade6,
            section_name="A",
            session=Classroom.Session.MORNING,
            homeroom_teacher=self.teacher,
        )

        self.student_a = Student.objects.create(
            student_code="GI-2026-1001",
            user=self.student_a_user,
            full_name="Satta Kamara",
            campus=self.campus_a,
            current_classroom=self.class_a,
            status=Student.Status.ACTIVE,
            is_waec_candidate=True,
            attendance_pct=Decimal("94.0"),
            yearly_attendance_pct=Decimal("94.0"),
            date_of_birth=date(2009, 6, 15),
            gender=Student.Gender.FEMALE,
        )
        self.student_b = Student.objects.create(
            student_code="GI-2026-1002",
            user=self.student_b_user,
            full_name="Samuel Doe",
            campus=self.campus_b,
            current_classroom=self.class_b,
            status=Student.Status.ACTIVE,
            is_waec_candidate=False,
            date_of_birth=date(2014, 3, 20),
            gender=Student.Gender.MALE,
        )

        # Subject & Grades (P1 locked=88, P2 unlocked/draft=42)
        self.subject_phy, _ = Subject.objects.get_or_create(
            code="PHY12",
            defaults={"name": "Physics", "division": self.div_sh, "sort_order": 1},
        )
        ClassSubjectAssignment.objects.create(
            classroom=self.class_a,
            subject=self.subject_phy,
            teacher=self.teacher,
        )
        GradeEntry.objects.create(
            student=self.student_a,
            classroom=self.class_a,
            subject=self.subject_phy,
            marking_period=self.mp1,
            score=Decimal("88.00"),
            teacher_remark="Strong lab performance.",
        )
        GradeEntry.objects.create(
            student=self.student_a,
            classroom=self.class_a,
            subject=self.subject_phy,
            marking_period=self.mp2,
            score=Decimal("42.00"),
            teacher_remark="DRAFT SECRET REMARK",
        )
        # Stored summaries deliberately reflect draft P2 so we prove they are NOT leaked.
        SubjectSummary.objects.create(
            student=self.student_a,
            classroom=self.class_a,
            subject=self.subject_phy,
            sem1_avg=Decimal("65.00"),
            yearly_avg=Decimal("65.00"),
            rank=4,
            standing=SubjectSummary.Standing.FAIL,
        )
        TermSummary.objects.create(
            student=self.student_a,
            classroom=self.class_a,
            sem1_avg=Decimal("65.00"),
            yearly_avg=Decimal("65.00"),
            rank=4,
            standing=TermSummary.Standing.FAIL,
        )

        # Timetable
        TimetableSlot.objects.create(
            classroom=self.class_a,
            day_of_week=1,
            period_number=1,
            subject=self.subject_phy,
            teacher=self.teacher,
        )

        # Attendance
        sess = AttendanceSession.objects.create(
            classroom=self.class_a,
            date=date(2026, 12, 18),
            taken_by=self.teacher,
        )
        AttendanceRecord.objects.create(
            session=sess,
            student=self.student_a,
            status=AttendanceRecord.Status.PRESENT,
            arrival_time=time(12, 50),
        )

        # WAEC
        WaecCandidate.objects.create(
            student=self.student_a,
            academic_year=self.year,
            exam_level=WaecCandidate.ExamLevel.WASSCE_G12,
            candidate_number="LR-2026-0091",
            registered_subjects=["Mathematics", "Physics", "English"],
            lab_practical_complete=True,
            mock_avg=Decimal("84.50"),
            exam_fee_status=WaecCandidate.FeeStatus.PAID,
            documents_complete=True,
            readiness_status=WaecCandidate.Readiness.READY,
        )

        # Library loans & materials
        self.book = LibraryBook.objects.create(
            campus=self.campus_a,
            code="PHY-101",
            title="Senior High Physics",
            author="Dr. Togba",
            total_copies=5,
            available_copies=4,
            shelf_location="S-2",
        )
        LibraryLoan.objects.create(
            book=self.book,
            borrower_student=self.student_a,
            issued_by=self.principal,
            due_date=date(2026, 12, 30),
            status=LibraryLoan.Status.ISSUED,
        )
        self.mat_sci = LibraryMaterial.objects.create(
            title="G12 Science Physics Notes",
            subject=self.subject_phy,
            grade_level=self.grade12,
            department=self.dept_sci,
            uploaded_by=self.teacher,
            pdf_file=SimpleUploadedFile("phy.pdf", b"%PDF-1.4\n%", content_type="application/pdf"),
            original_filename="phy.pdf",
            file_size=10,
        )
        self.mat_arts = LibraryMaterial.objects.create(
            title="G12 Arts Only Notes",
            subject=self.subject_phy,
            grade_level=self.grade12,
            department=self.dept_arts,
            uploaded_by=self.teacher,
            pdf_file=SimpleUploadedFile("arts.pdf", b"%PDF-1.4\n%", content_type="application/pdf"),
            original_filename="arts.pdf",
            file_size=10,
        )

        # Finance invoices & receipts
        self.invoice_a = StudentInvoice.objects.create(
            invoice_number="INV-2026-1001",
            student=self.student_a,
            academic_year=self.year,
            session="evening",
            itemized={"tuition": 50000},
            total_lrd=Decimal("50000.00"),
            discount_lrd=Decimal("0.00"),
            paid_lrd=Decimal("30000.00"),
            balance_lrd=Decimal("20000.00"),
            status=StudentInvoice.Status.PARTIAL,
        )
        self.receipt_a = PaymentReceipt.objects.create(
            receipt_number="RCP-2026-1001",
            invoice=self.invoice_a,
            method=PaymentReceipt.Method.LONESTAR_MTN_MOMO,
            tendered_currency=PaymentReceipt.Currency.LRD,
            tendered_amount=Decimal("30000.00"),
            fx_rate_lrd_per_usd=Decimal("192.00"),
            settled_amount_lrd=Decimal("30000.00"),
            recorded_by=self.bursar,
            paid_at=timezone.now(),
        )
        self.invoice_b = StudentInvoice.objects.create(
            invoice_number="INV-2026-1002",
            student=self.student_b,
            academic_year=self.year,
            session="morning",
            itemized={"tuition": 40000},
            total_lrd=Decimal("40000.00"),
            paid_lrd=Decimal("10000.00"),
            balance_lrd=Decimal("30000.00"),
            status=StudentInvoice.Status.PARTIAL,
        )
        self.receipt_b = PaymentReceipt.objects.create(
            receipt_number="RCP-2026-1002",
            invoice=self.invoice_b,
            method=PaymentReceipt.Method.CASH,
            tendered_currency=PaymentReceipt.Currency.LRD,
            tendered_amount=Decimal("10000.00"),
            fx_rate_lrd_per_usd=Decimal("192.00"),
            settled_amount_lrd=Decimal("10000.00"),
            recorded_by=self.bursar,
            paid_at=timezone.now(),
        )

        # Bus route & assignment
        route = BusRoute.objects.create(
            campus=self.campus_a,
            code="PV-01",
            name="Paynesville Red Light Shuttle",
            vehicle_plate="RL-2041",
            seat_capacity=40,
            driver_name="James Kollie",
            driver_phone="+231775551100",
        )
        stop1 = BusStop.objects.create(
            route=route,
            order=1,
            stop_name="Red Light Junction",
            pickup_time=time(11, 30),
            dropoff_time=time(18, 0),
        )
        StudentBusAssignment.objects.create(
            student=self.student_a,
            route=route,
            stop=stop1,
            academic_year=self.year,
        )

        # Announcements (mixed targeting)
        now = timezone.now()
        Announcement.objects.create(
            title="All Campus Notice",
            body="Welcome back.",
            audience_type=Announcement.AudienceType.ALL_CAMPUS,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="Students Only Notice",
            body="Wear full uniform.",
            audience_type=Announcement.AudienceType.STUDENTS_ONLY,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="Paynesville Campus Notice",
            body="Gate closes at 18:15.",
            audience_type=Announcement.AudienceType.CAMPUS,
            target_campus=self.campus_a,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="Sinkor Only Notice",
            body="Sinkor assembly.",
            audience_type=Announcement.AudienceType.CAMPUS,
            target_campus=self.campus_b,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="Grade 6 Only Notice",
            body="Elementary spelling bee.",
            audience_type=Announcement.AudienceType.GRADE,
            target_grade=self.grade6,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="Parents Only Notice",
            body="PTA dues.",
            audience_type=Announcement.AudienceType.PARENTS_ONLY,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="WAEC Briefing",
            body="Mock exam schedule.",
            audience_type=Announcement.AudienceType.WAEC_CANDIDATES,
            status=Announcement.Status.PUBLISHED,
            published_at=now,
            created_by=self.principal,
            published_by=self.principal,
        )
        Announcement.objects.create(
            title="Draft Secret Notice",
            body="Unpublished draft.",
            audience_type=Announcement.AudienceType.ALL_CAMPUS,
            status=Announcement.Status.DRAFT,
            created_by=self.principal,
        )

    def _auth(self, user, role):
        return {"HTTP_AUTHORIZATION": bearer_for(user, role)}

    def test_student_portal_me_returns_scoped_payload_and_hides_draft_grades(self):
        res = self.client.get(
            "/api/demo/v1/portal/student/me/",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()

        self.assertEqual(data["student"]["student_code"], "GI-2026-1001")
        self.assertEqual(len(data["timetable"]["slots"]), 1)
        self.assertEqual(data["attendance"]["summary"]["present"], 1)
        self.assertEqual(data["waec"]["exam_level"], WaecCandidate.ExamLevel.WASSCE_G12)
        self.assertEqual(len(data["library"]["loans"]), 1)

        # Only Science (matching) material is included; Arts is excluded.
        mat_titles = [m["title"] for m in data["library"]["materials"]]
        self.assertIn("G12 Science Physics Notes", mat_titles)
        self.assertNotIn("G12 Arts Only Notes", mat_titles)

        # Own invoice & receipt only.
        self.assertEqual(data["fees"]["summary"]["total_balance_lrd"], 20000.0)
        self.assertEqual(len(data["fees"]["invoices"]), 1)
        self.assertEqual(data["fees"]["invoices"][0]["invoice_number"], "INV-2026-1001")
        self.assertEqual(len(data["fees"]["receipts"]), 1)
        self.assertEqual(data["fees"]["receipts"][0]["receipt_number"], "RCP-2026-1001")

        # Bus route & stop
        self.assertEqual(data["transport"]["route_code"], "PV-01")
        self.assertEqual(data["transport"]["assigned_stop"]["stop_name"], "Red Light Junction")

        # Published-only grades: P1=88 visible, P2 draft hidden, avg recomputed=88.0, rank=None
        grades = data["grades"]
        self.assertTrue(grades["has_unpublished_periods"])
        self.assertEqual(grades["published_scopes"]["semester_1"], True)
        self.assertEqual(grades["published_scopes"]["semester_2"], False)
        phy = grades["subjects"][0]
        self.assertEqual(phy["scores"]["P1"], 88.0)
        self.assertIsNone(phy["scores"]["P2"])
        self.assertEqual(phy["sem1_avg"], 88.0)
        self.assertEqual(phy["yearly_avg"], 88.0)
        self.assertIsNone(phy["rank"])
        self.assertEqual(phy["standing"], SubjectSummary.Standing.HONOR_ROLL)
        self.assertEqual(grades["term_summary"]["yearly_avg"], 88.0)
        self.assertIsNone(grades["term_summary"]["rank"])
        remarks = [r["remark"] for r in phy["remarks"]]
        self.assertIn("Strong lab performance.", remarks)
        self.assertNotIn("DRAFT SECRET REMARK", remarks)

        # Strict announcement targeting
        titles = {a["title"] for a in data["announcements"]}
        self.assertEqual(
            titles,
            {
                "All Campus Notice",
                "Students Only Notice",
                "Paynesville Campus Notice",
                "WAEC Briefing",
            },
        )

    def test_announcements_endpoint_enforces_strict_student_targeting(self):
        res = self.client.get(
            "/api/demo/v1/announcements/",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(res.status_code, 200)
        titles = {row["title"] for row in res.json()["results"]}
        self.assertEqual(
            titles,
            {
                "All Campus Notice",
                "Students Only Notice",
                "Paynesville Campus Notice",
                "WAEC Briefing",
            },
        )

    def test_report_card_pdf_published_and_clearance_hold_gating(self):
        # Locked P1 succeeds when cleared
        ok_p1 = self.client.get(
            f"/api/demo/v1/reports/student/{self.student_a.pk}/report-card.pdf"
            f"?scope=period&marking_period_id={self.mp1.pk}",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(ok_p1.status_code, 200)
        self.assertTrue(ok_p1.content.startswith(b"%PDF"))

        # Unlocked P2 rejected with 403 period_unpublished
        bad_p2 = self.client.get(
            f"/api/demo/v1/reports/student/{self.student_a.pk}/report-card.pdf"
            f"?scope=period&marking_period_id={self.mp2.pk}",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(bad_p2.status_code, 403)
        self.assertEqual(bad_p2.json()["code"], "period_unpublished")

        # Semester 2 has no locked periods -> 403 period_unpublished
        bad_sem2 = self.client.get(
            f"/api/demo/v1/reports/student/{self.student_a.pk}/report-card.pdf?scope=semester_2",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(bad_sem2.status_code, 403)
        self.assertEqual(bad_sem2.json()["code"], "period_unpublished")

        # Enable clearance hold -> 403 clearance_hold
        self.config.hold_blocks_portal_report_card = True
        self.config.save(update_fields=["hold_blocks_portal_report_card"])
        ExamClearance.objects.create(
            student=self.student_a,
            marking_period=self.mp1,
            status=ExamClearance.Status.HOLD,
        )
        held = self.client.get(
            f"/api/demo/v1/reports/student/{self.student_a.pk}/report-card.pdf?scope=annual",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(held.status_code, 403)
        self.assertEqual(held.json()["code"], "clearance_hold")

    def test_receipt_pdf_and_cross_student_denials(self):
        # Own receipt PDF succeeds
        own = self.client.get(
            f"/api/demo/v1/fees/receipts/{self.receipt_a.pk}.pdf",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(own.status_code, 200)
        self.assertTrue(own.content.startswith(b"%PDF"))

        # Other student's receipt PDF -> 403 + audit event
        other_rec = self.client.get(
            f"/api/demo/v1/fees/receipts/{self.receipt_b.pk}.pdf",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(other_rec.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                actor=self.student_a_user,
                action="portal_access_denied",
                entity_type="payment_receipt",
                entity_id=str(self.receipt_b.pk),
            ).exists()
        )

        # Other student's report card PDF -> 403 + audit event
        other_rc = self.client.get(
            f"/api/demo/v1/reports/student/{self.student_b.pk}/report-card.pdf?scope=annual",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(other_rc.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                actor=self.student_a_user,
                action="portal_access_denied",
                entity_type="student",
                entity_id=str(self.student_b.pk),
            ).exists()
        )

        # Cannot void a receipt or access staff/parent endpoints
        for method, url in (
            ("post", f"/api/demo/v1/fees/payments/{self.receipt_a.pk}/void/"),
            ("get", "/api/demo/v1/fees/invoices/"),
            ("get", "/api/demo/v1/portal/parent/children/"),
            ("get", "/api/demo/v1/students/"),
            ("get", "/api/demo/v1/audit-logs/"),
        ):
            if method == "post":
                res = self.client.post(
                    url,
                    {"reason": "Attempted student void"},
                    content_type="application/json",
                    HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                    **self._auth(self.student_a_user, "student"),
                )
            else:
                res = self.client.get(url, **self._auth(self.student_a_user, "student"))
            self.assertEqual(res.status_code, 403, f"Expected 403 on {method.upper()} {url}")

    def test_non_student_roles_and_withdrawn_student_denied_graduated_allowed(self):
        for user, role in (
            (self.parent_user, "parent"),
            (self.teacher, "teacher"),
            (self.principal, "principal"),
        ):
            res = self.client.get(
                "/api/demo/v1/portal/student/me/",
                **self._auth(user, role),
            )
            self.assertEqual(res.status_code, 403)

        self.student_a.status = Student.Status.WITHDRAWN
        self.student_a.save(update_fields=["status"])
        denied = self.client.get(
            "/api/demo/v1/portal/student/me/",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(denied.status_code, 403)

        self.student_a.status = Student.Status.GRADUATED
        self.student_a.save(update_fields=["status"])
        allowed = self.client.get(
            "/api/demo/v1/portal/student/me/",
            **self._auth(self.student_a_user, "student"),
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json()["student"]["status"], Student.Status.GRADUATED)
