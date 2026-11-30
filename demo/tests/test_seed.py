"""Idempotent local Gojo seed tests."""

import os

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import User
from demo.models import (
    AttendanceRecord,
    AttendanceSession,
    Classroom,
    Student,
    StudentInvoice,
    WaecCandidate,
)
from demo.service.period_times import period_times_for_session
from demo.service.timetable_service import classroom_payload

NEW_PASSWORD = "Correct-horse-battery-9"
PASSWORD = "Correct-horse-battery-1"


class SeedGojoDemoTests(TestCase):
    def test_seed_is_local_and_repeatable(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                call_command("seed_gojo_demo")
        with override_settings(DEBUG=True):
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
        self.assertEqual(User.objects.filter(app_scope=User.AppScope.DEMO).count(), 4761)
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
        user.set_password(PASSWORD)
        user.display_name = "Changed"
        user.save()
        os.environ["SEED_GOJO_PASSWORD"] = NEW_PASSWORD
        try:
            with override_settings(DEBUG=True):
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
