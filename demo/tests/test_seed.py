"""Idempotent local Gojo seed tests."""

import os
import tempfile

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import User
from demo.models import (
    AcademicYear,
    AdmissionApplicant,
    Announcement,
    AttendanceRecord,
    AttendanceSession,
    BusRoute,
    BusStop,
    Campus,
    Classroom,
    ExamClearance,
    FeeSchedule,
    GradeEntry,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    MarkingPeriod,
    ParentInquiry,
    PaymentReceipt,
    SmsWallet,
    SmsWalletTransaction,
    Student,
    StudentBusAssignment,
    StudentInvoice,
    SubjectSummary,
    TermSummary,
    WaecCandidate,
)
from demo.service.ai_context_service import ai_status_payload
from demo.service.library_service import list_materials_queryset, open_material_file
from demo.service.period_times import period_times_for_session
from demo.service.promotion_service import preview_promotions
from demo.service.report_service import (
    build_student_report_card_pdf,
    build_student_transcript_pdf,
)
from demo.service.timetable_service import classroom_payload

NEW_PASSWORD = "Correct-horse-battery-9"
PASSWORD = "Correct-horse-battery-1"


class SeedGojoDemoTests(TestCase):
    def test_seed_is_local_and_repeatable(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                call_command("seed_gojo_demo")
        with tempfile.TemporaryDirectory() as media_tmp:
            with override_settings(DEBUG=True, MEDIA_ROOT=media_tmp):
                old = os.environ.get("SEED_GOJO_PASSWORD")
                os.environ["SEED_GOJO_PASSWORD"] = ""
                try:
                    with self.assertRaises(CommandError):
                        call_command("seed_gojo_demo")
                    os.environ["SEED_GOJO_PASSWORD"] = NEW_PASSWORD
                    call_command("seed_gojo_demo")
                    call_command("seed_gojo_demo")
                finally:
                    if old is None:
                        os.environ.pop("SEED_GOJO_PASSWORD", None)
                    else:
                        os.environ["SEED_GOJO_PASSWORD"] = old
            self._assert_sprint_seed_deliverables(media_tmp)
        self.assertEqual(User.objects.filter(app_scope=User.AppScope.DEMO).count(), 4762)
        user = User.objects.get(email="satoru.gojo@gojo.test")
        self.assertEqual(user.display_name, "Satoru Gojo")
        self.assertTrue(user.check_password(NEW_PASSWORD))
        year = timezone.localdate().year
        satta_alias = f"gi-{year}-0000"
        satta = User.objects.get(app_scope=User.AppScope.DEMO, login_alias=satta_alias)
        self.assertFalse(satta.email)
        satta_student = Student.objects.get(student_code=f"GI-{year}-0000")
        evening = Classroom.objects.get(
            campus__code="paynesville",
            grade_level__name="Grade 11",
            department__name="General Science",
            section_name="",
        )
        self.assertEqual(evening.session, Classroom.Session.EVENING)
        self.assertEqual(satta_student.current_classroom_id, evening.pk)
        payload = classroom_payload(evening)
        self.assertEqual(payload["period_times"][0]["starts_at"], "17:00")
        self.assertEqual(
            period_times_for_session(Classroom.Session.EVENING)[0]["starts_at"],
            "17:00",
        )
        self.assertFalse(
            Classroom.objects.filter(
                grade_level__name__in=["Grade 10", "Grade 11", "Grade 12"],
                section_name__in=["A", "B"],
            ).exists()
        )
        sinkor_eleven = Classroom.objects.filter(
            campus__code="sinkor",
            grade_level__name="Grade 11",
            section_name="",
        )
        self.assertEqual(sinkor_eleven.count(), 7)
        self.assertTrue(
            all(row.session == Classroom.Session.MORNING for row in sinkor_eleven)
        )
        korto = User.objects.get(app_scope=User.AppScope.DEMO, login_alias="korto.flomo")
        self.assertFalse(korto.email)
        self.assertFalse(korto.phone)
        today = timezone.localdate()
        self.assertEqual(
            AttendanceSession.objects.filter(date=today, locked_at__isnull=False).count(),
            3,
        )
        g9_g12 = Student.objects.filter(
            status__in=["active", "honor_roll", "at_risk"],
            current_classroom__grade_level__name__in=["Grade 9", "Grade 12"],
        )
        self.assertTrue(g9_g12.exists())
        self.assertFalse(
            g9_g12.exclude(
                pk__in=WaecCandidate.objects.values_list("student_id", flat=True)
            ).exists()
        )
        student_count = Student.objects.count()
        invoice_count = StudentInvoice.objects.count()
        attendance_count = AttendanceRecord.objects.count()
        grade_entry_count = GradeEntry.objects.count()
        subject_summary_count = SubjectSummary.objects.count()
        term_summary_count = TermSummary.objects.count()
        waec_count = WaecCandidate.objects.count()

        self.assertGreater(grade_entry_count, 0)
        self.assertGreater(subject_summary_count, 0)
        self.assertGreater(term_summary_count, 0)
        self.assertEqual(
            set(
                GradeEntry.objects.values_list("marking_period__code", flat=True).distinct()
            ),
            {"P1", "P2", "P3", "SEM1_EXAM", "P4", "P5", "P6", "SEM2_EXAM"},
        )
        self.assertEqual(
            set(
                MarkingPeriod.objects.filter(is_locked=True).values_list("code", flat=True)
            ),
            {"P1", "P2", "P3", "SEM1_EXAM"},
        )
        self.assertEqual(
            WaecCandidate.objects.filter(mock_avg__isnull=True).count(),
            0,
        )
        self.assertEqual(
            set(WaecCandidate.objects.values_list("readiness_status", flat=True).distinct()),
            {
                WaecCandidate.Readiness.READY,
                WaecCandidate.Readiness.FEE_PENDING,
                WaecCandidate.Readiness.AT_RISK,
            },
        )

        memberships = list(user.memberships.all())
        report_pdf, _report_name = build_student_report_card_pdf(
            satta_student.pk, {"scope": "annual"}, memberships, user
        )
        self.assertTrue(report_pdf.startswith(b"%PDF-"))
        transcript_pdf, _transcript_name = build_student_transcript_pdf(
            satta_student.pk, memberships, user
        )
        self.assertTrue(transcript_pdf.startswith(b"%PDF-"))

        from_year = AcademicYear.objects.get(is_current=True)
        to_year = AcademicYear.objects.filter(is_current=False).first()
        self.assertIsNotNone(to_year)
        promo = preview_promotions(
            {"from_year": str(from_year.pk), "to_year": str(to_year.pk)},
            memberships,
        )
        outcomes = {row["recommended_outcome"] for row in promo["rows"]}
        self.assertTrue({"promoted", "retained", "graduated"}.issubset(outcomes))

        user.set_password(PASSWORD)
        user.display_name = "Changed"
        user.save()
        os.environ["SEED_GOJO_PASSWORD"] = NEW_PASSWORD
        try:
            with tempfile.TemporaryDirectory() as media_tmp2:
                with override_settings(DEBUG=True, MEDIA_ROOT=media_tmp2):
                    call_command("seed_gojo_demo")
        finally:
            os.environ.pop("SEED_GOJO_PASSWORD", None)
        user.refresh_from_db()
        self.assertTrue(user.check_password(PASSWORD))
        self.assertEqual(user.display_name, "Changed")
        self.assertEqual(user.memberships.get().role, "principal")
        self.assertEqual(Student.objects.count(), student_count)
        self.assertEqual(StudentInvoice.objects.count(), invoice_count)
        self.assertEqual(AttendanceRecord.objects.count(), attendance_count)
        self.assertEqual(GradeEntry.objects.count(), grade_entry_count)
        self.assertEqual(SubjectSummary.objects.count(), subject_summary_count)
        self.assertEqual(TermSummary.objects.count(), term_summary_count)
        self.assertEqual(WaecCandidate.objects.count(), waec_count)

    def _assert_sprint_seed_deliverables(self, media_tmp):
        # Admissions: all stages covered, valid campus/grade pairs, enrolled student linked.
        stages = set(AdmissionApplicant.objects.values_list("stage", flat=True))
        self.assertTrue(
            {
                AdmissionApplicant.Stage.INQUIRY,
                AdmissionApplicant.Stage.APPLICATION,
                AdmissionApplicant.Stage.PLACEMENT_TEST,
                AdmissionApplicant.Stage.ACCEPTED,
                AdmissionApplicant.Stage.ENROLLED,
                AdmissionApplicant.Stage.DECLINED,
            }.issubset(stages)
        )
        enrolled = AdmissionApplicant.objects.get(stage=AdmissionApplicant.Stage.ENROLLED)
        self.assertIsNotNone(enrolled.converted_student_id)
        for applicant in AdmissionApplicant.objects.select_related("target_campus", "target_grade"):
            self.assertTrue(
                applicant.target_campus.grades_served.filter(pk=applicant.target_grade_id).exists()
            )

        # Fees: Morning & Evening schedules for same lines with evening lower; partial, voided, USD, mixed clearance.
        morning_schedules = FeeSchedule.objects.filter(session=FeeSchedule.Session.MORNING)
        self.assertTrue(morning_schedules.exists())
        for morning in morning_schedules:
            evening = FeeSchedule.objects.get(
                academic_year=morning.academic_year,
                campus=morning.campus,
                division=morning.division,
                session=FeeSchedule.Session.EVENING,
            )
            self.assertLess(evening.tuition_lrd, morning.tuition_lrd)
        self.assertTrue(StudentInvoice.objects.filter(status=StudentInvoice.Status.PARTIAL).exists())
        self.assertTrue(PaymentReceipt.objects.filter(status=PaymentReceipt.Status.VOIDED).exists())
        self.assertTrue(
            PaymentReceipt.objects.filter(
                tendered_currency=PaymentReceipt.Currency.USD,
                status=PaymentReceipt.Status.CONFIRMED,
            ).exists()
        )
        clearance_statuses = set(ExamClearance.objects.values_list("status", flat=True))
        self.assertEqual(
            clearance_statuses,
            {
                ExamClearance.Status.CLEARED,
                ExamClearance.Status.CONDITIONAL,
                ExamClearance.Status.HOLD,
            },
        )

        # Library: issued & overdue loans, ~300 PDFs across grades/departments, Grade 11 subject+dept match.
        loan_statuses = set(LibraryLoan.objects.values_list("status", flat=True))
        self.assertTrue({LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE}.issubset(loan_statuses))
        self.assertGreaterEqual(LibraryMaterial.objects.count(), 250)
        satta_user = User.objects.get(
            app_scope=User.AppScope.DEMO,
            login_alias=f"gi-{timezone.localdate().year}-0000",
        )
        satta_memberships = list(satta_user.memberships.all())
        with override_settings(DEBUG=True, MEDIA_ROOT=media_tmp):
            visible_qs = list_materials_queryset({}, satta_memberships, satta_user)
            self.assertTrue(
                visible_qs.filter(
                    grade_level__name="Grade 11",
                    department__name="General Science",
                    subject__code="physics",
                ).exists()
            )
            self.assertFalse(
                visible_qs.filter(
                    grade_level__name="Grade 11",
                    department__name="General Arts",
                ).exists()
            )
            sample_mat = visible_qs.filter(
                grade_level__name="Grade 11",
                department__name="General Science",
            ).first()
            pdf_bytes, _filename = open_material_file(sample_mat.pk, satta_memberships, satta_user)
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        # Bus routes: every campus has a route with ordered stops and assigned students.
        for campus in Campus.objects.all():
            routes = BusRoute.objects.filter(campus=campus)
            self.assertTrue(routes.exists(), f"Missing bus route for {campus.code}")
            route = routes.first()
            orders = list(BusStop.objects.filter(route=route).order_by("order").values_list("order", flat=True))
            self.assertGreaterEqual(len(orders), 3)
            self.assertEqual(orders, list(range(1, len(orders) + 1)))
            self.assertTrue(StudentBusAssignment.objects.filter(route=route).exists())

        # Announcements & SMS wallet: published + draft, no live SMS sent, wallet has balance + top-up.
        self.assertTrue(Announcement.objects.filter(status=Announcement.Status.PUBLISHED).exists())
        self.assertTrue(Announcement.objects.filter(status=Announcement.Status.DRAFT).exists())
        self.assertEqual(
            Announcement.objects.filter(actual_sms_sent__gt=0).count(),
            0,
        )
        wallet = SmsWallet.objects.get(singleton=True)
        self.assertGreater(wallet.balance_lrd, 0)
        self.assertTrue(
            SmsWalletTransaction.objects.filter(
                wallet=wallet,
                transaction_type=SmsWalletTransaction.TransactionType.TOPUP,
            ).exists()
        )
        self.assertTrue(ParentInquiry.objects.exists())

        # AI Assist stays unconfigured when no API key is set.
        principal = User.objects.get(email="satoru.gojo@gojo.test")
        with override_settings(AI_PROVIDER="", AI_API_KEY="", AI_MODEL=""):
            ai_status = ai_status_payload(list(principal.memberships.all()))
            self.assertFalse(ai_status["configured"])

        # Seeded demo users and students receive deterministic PNG avatars.
        self.assertEqual(
            User.objects.filter(app_scope=User.AppScope.DEMO, avatar="").count(),
            0,
        )
        self.assertEqual(Student.objects.filter(photo="").count(), 0)
        self.assertTrue(principal.avatar.name.endswith(".png"))
        with override_settings(DEBUG=True, MEDIA_ROOT=media_tmp):
            from core.integrations.storage import media_storage

            self.assertTrue(media_storage().exists(principal.avatar.name))

        # Snapshot counts to verify re-run idempotency.
        counts_before = {
            "applicants": AdmissionApplicant.objects.count(),
            "schedules": FeeSchedule.objects.count(),
            "receipts": PaymentReceipt.objects.count(),
            "clearances": ExamClearance.objects.count(),
            "books": LibraryBook.objects.count(),
            "loans": LibraryLoan.objects.count(),
            "materials": LibraryMaterial.objects.count(),
            "routes": BusRoute.objects.count(),
            "stops": BusStop.objects.count(),
            "bus_assignments": StudentBusAssignment.objects.count(),
            "announcements": Announcement.objects.count(),
            "wallet_txns": SmsWalletTransaction.objects.count(),
            "inquiries": ParentInquiry.objects.count(),
        }
        os.environ["SEED_GOJO_PASSWORD"] = NEW_PASSWORD
        try:
            with override_settings(DEBUG=True, MEDIA_ROOT=media_tmp):
                call_command("seed_gojo_demo")
        finally:
            os.environ.pop("SEED_GOJO_PASSWORD", None)
        counts_after = {
            "applicants": AdmissionApplicant.objects.count(),
            "schedules": FeeSchedule.objects.count(),
            "receipts": PaymentReceipt.objects.count(),
            "clearances": ExamClearance.objects.count(),
            "books": LibraryBook.objects.count(),
            "loans": LibraryLoan.objects.count(),
            "materials": LibraryMaterial.objects.count(),
            "routes": BusRoute.objects.count(),
            "stops": BusStop.objects.count(),
            "bus_assignments": StudentBusAssignment.objects.count(),
            "announcements": Announcement.objects.count(),
            "wallet_txns": SmsWalletTransaction.objects.count(),
            "inquiries": ParentInquiry.objects.count(),
        }
        self.assertEqual(counts_after, counts_before)
