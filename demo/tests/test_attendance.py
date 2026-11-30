"""Daily attendance bulk upsert, lock/unlock, rollups, and absence alerts."""

import uuid
from datetime import date
from unittest.mock import patch

from django.test import TestCase, override_settings

from core.models import NotificationLog, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AbsenceAlert,
    AttendanceRecord,
    AttendanceSession,
    Campus,
    Classroom,
    GuardianProfile,
    SchoolConfig,
    Student,
    StudentGuardianLink,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile
from demo.tasks import dispatch_absence_alerts

ATTENDANCE = "/api/demo/v1/attendance/"
STUDENTS = "/api/demo/v1/students/"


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
    MEDIA_ROOT="/tmp/gojo-test-media-attendance",
    CELERY_BROKER_URL="",
    REDIS_URL="",
    STORAGES={
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {
                "location": "/tmp/gojo-test-media-attendance",
                "base_url": "/media/",
            },
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    },
)
class AttendanceRegisterTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.principal = _person("principal.attendance@gojo.test", "principal")
        self.registrar = _person("registrar.attendance@gojo.test", "registrar")
        self.teacher_a = _person("teacher.a.attendance@gojo.test", "teacher")
        self.teacher_b = _person("teacher.b.attendance@gojo.test", "teacher")
        self.paynesville = Campus.objects.get(code="paynesville")
        self.classroom_a = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 6",
            section_name="A",
        )
        self.classroom_b = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 6",
            section_name="B",
        )
        self.classroom_a.homeroom_teacher = self.teacher_a
        self.classroom_a.save(update_fields=["homeroom_teacher"])
        config = SchoolConfig.objects.get()
        config.absence_alert_trigger = SchoolConfig.AbsenceAlertTrigger.MANUAL
        config.save(update_fields=["absence_alert_trigger"])
        self.session_date = "2026-11-26"

    def _enroll(self, name, classroom=None, guardian=None):
        classroom = classroom or self.classroom_a
        body = {
            "full_name": name,
            "campus_id": str(self.paynesville.pk),
            "classroom_id": str(classroom.pk),
            "date_of_birth": "2014-05-01",
            "gender": "female",
        }
        if guardian is not None:
            body["primary_guardian_id"] = str(guardian.pk)
        response = self.client.post(
            STUDENTS,
            data=body,
            content_type="application/json",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def _guardian(self, **extra):
        defaults = {
            "full_name": "Helena Flomo",
            "phone": "+231886550101",
            "email": f"helena.{uuid.uuid4().hex[:8]}@gojo.test",
            "sms_consent": True,
            "email_consent": True,
        }
        defaults.update(extra)
        return GuardianProfile.objects.create(**defaults)

    def _records_payload(self, students, *, absent_ids=None, late_ids=None):
        absent_ids = set(absent_ids or [])
        late_ids = set(late_ids or [])
        rows = []
        for student in students:
            status = "Present"
            arrival = None
            if student["id"] in absent_ids:
                status = "Absent"
            elif student["id"] in late_ids:
                status = "Late"
                arrival = "08:15"
            rows.append(
                {
                    "student_id": student["id"],
                    "status": status,
                    "arrival_time": arrival,
                    "remark": "",
                }
            )
        return rows

    def _bulk(self, students, user, role, *, key=None, classroom=None, **kwargs):
        classroom = classroom or self.classroom_a
        headers = _auth(user, role)
        if key:
            headers["HTTP_IDEMPOTENCY_KEY"] = key
        body = {
            "classroom_id": str(classroom.pk),
            "date": self.session_date,
            "records": self._records_payload(students, **kwargs),
        }
        return self.client.post(
            f"{ATTENDANCE}bulk/",
            data=body,
            content_type="application/json",
            **headers,
        )

    def test_bulk_forty_students_atomic_and_percentages(self):
        guardian = self._guardian()
        students = [
            self._enroll(f"Student {index:02d}", guardian=guardian) for index in range(40)
        ]
        response = self._bulk(students, self.teacher_a, "teacher")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(AttendanceSession.objects.count(), 1)
        self.assertEqual(AttendanceRecord.objects.count(), 40)
        session = AttendanceSession.objects.get()
        self.assertIsNotNone(session.locked_at)

        detail = self.client.get(
            f"{STUDENTS}{students[0]['id']}/",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(detail.json()["attendance_pct"], 100.0)
        self.assertEqual(detail.json()["yearly_avg_pct"], 100.0)

    def test_idempotent_replay_no_duplicates(self):
        students = [self._enroll("Idem One"), self._enroll("Idem Two")]
        key = str(uuid.uuid4())
        first = self._bulk(students, self.teacher_a, "teacher", key=key)
        self.assertEqual(first.status_code, 200, first.content)
        second = self._bulk(students, self.teacher_a, "teacher", key=key)
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(AttendanceSession.objects.count(), 1)
        self.assertEqual(AttendanceRecord.objects.count(), 2)

    def test_teacher_unassigned_class_forbidden(self):
        students = [self._enroll("Other Class", classroom=self.classroom_b)]
        response = self._bulk(
            students,
            self.teacher_a,
            "teacher",
            classroom=self.classroom_b,
        )
        self.assertEqual(response.status_code, 403, response.content)

    def test_lock_blocks_resubmit_until_unlock(self):
        students = [self._enroll("Lock Kid")]
        first = self._bulk(students, self.teacher_a, "teacher")
        self.assertEqual(first.status_code, 200, first.content)
        session_id = first.json()["session_id"]
        blocked = self._bulk(students, self.teacher_a, "teacher", key=str(uuid.uuid4()))
        self.assertEqual(blocked.status_code, 409, blocked.content)

        unlock = self.client.post(
            f"{ATTENDANCE}sessions/{session_id}/unlock/",
            data={},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(unlock.status_code, 200, unlock.content)
        self.assertFalse(unlock.json()["locked"])

        again = self._bulk(students, self.teacher_a, "teacher", key=str(uuid.uuid4()))
        self.assertEqual(again.status_code, 200, again.content)
        self.assertTrue(again.json()["locked"])

    def test_absence_alerts_respect_consent_and_manual_dispatch(self):
        sms_on = self._guardian(sms_consent=True, email_consent=False)
        email_on = self._guardian(
            full_name="Email Guardian",
            phone="+231886550202",
            sms_consent=False,
            email_consent=True,
        )
        muted = self._guardian(
            full_name="Muted Guardian",
            phone="+231886550303",
            sms_consent=False,
            email_consent=False,
        )
        a = self._enroll("Absent A", guardian=sms_on)
        b = self._enroll("Absent B", guardian=email_on)
        c = self._enroll("Absent C", guardian=muted)
        students = [a, b, c]
        response = self._bulk(
            students,
            self.teacher_a,
            "teacher",
            absent_ids={a["id"], b["id"], c["id"]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(AbsenceAlert.objects.count(), 2)
        self.assertEqual(
            AbsenceAlert.objects.filter(channel=AbsenceAlert.Channel.SMS).count(),
            1,
        )
        self.assertEqual(
            AbsenceAlert.objects.filter(channel=AbsenceAlert.Channel.EMAIL).count(),
            1,
        )
        self.assertTrue(
            AbsenceAlert.objects.filter(status=AbsenceAlert.Status.PENDING).exists()
        )

        with patch(
            "demo.tasks.deliver",
            return_value=NotificationLog.Status.UNCONFIGURED,
        ) as mocked:
            dispatch = self.client.post(
                f"{ATTENDANCE}alerts/dispatch/",
                data={"date": self.session_date, "campus_id": str(self.paynesville.pk)},
                content_type="application/json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **_auth(self.principal, "principal"),
            )
            self.assertEqual(dispatch.status_code, 200, dispatch.content)
            self.assertEqual(dispatch.json()["dispatched_count"], 2)
            self.assertEqual(mocked.call_count, 2)

        self.assertEqual(
            AbsenceAlert.objects.filter(status=AbsenceAlert.Status.DISPATCHED).count(),
            2,
        )

    def test_summary_campus_rate_locked_only(self):
        guardian = self._guardian()
        students = [self._enroll("Rate One", guardian=guardian), self._enroll("Rate Two", guardian=guardian)]
        bulk = self._bulk(
            students,
            self.teacher_a,
            "teacher",
            absent_ids={students[0]["id"]},
        )
        self.assertEqual(bulk.status_code, 200, bulk.content)
        summary = self.client.get(
            f"{ATTENDANCE}summary/",
            data={
                "date": self.session_date,
                "campus": str(self.paynesville.pk),
                "classroom": str(self.classroom_a.pk),
            },
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(summary.status_code, 200, summary.content)
        body = summary.json()
        self.assertEqual(body["counters"]["Absent"], 1)
        self.assertEqual(body["counters"]["Present"], 1)
        self.assertEqual(body["campus_attendance_pct"], 50.0)
        self.assertTrue(body["locked"])
        self.assertEqual(len(body["records"]), 2)

    def test_auto_trigger_defers_without_broker(self):
        config = SchoolConfig.objects.get()
        config.absence_alert_trigger = SchoolConfig.AbsenceAlertTrigger.AUTO
        config.save(update_fields=["absence_alert_trigger"])
        guardian = self._guardian(sms_consent=True, email_consent=False)
        student = self._enroll("Auto Absent", guardian=guardian)
        response = self._bulk(
            [student],
            self.teacher_a,
            "teacher",
            absent_ids={student["id"]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["alerts_dispatch_deferred"])
        self.assertEqual(
            AbsenceAlert.objects.filter(status=AbsenceAlert.Status.PENDING).count(),
            1,
        )

    def test_partial_roster_rejected(self):
        students = [self._enroll("Full One"), self._enroll("Full Two")]
        body = {
            "classroom_id": str(self.classroom_a.pk),
            "date": self.session_date,
            "records": [
                {
                    "student_id": students[0]["id"],
                    "status": "Present",
                    "arrival_time": None,
                    "remark": "",
                }
            ],
        }
        response = self.client.post(
            f"{ATTENDANCE}bulk/",
            data=body,
            content_type="application/json",
            **_auth(self.teacher_a, "teacher"),
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(AttendanceRecord.objects.count(), 0)
