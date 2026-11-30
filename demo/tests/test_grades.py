"""Liberian gradebook averages, locks, and audit writes."""

from decimal import Decimal

from django.test import TestCase, override_settings

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    Campus,
    ClassSubjectAssignment,
    Classroom,
    GradeEntry,
    MarkingPeriod,
    SchoolConfig,
    Student,
    Subject,
    SubjectSummary,
    TermSummary,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.grading_service import (
    competition_ranks,
    semester_average,
    yearly_average,
)
from demo.service.school_service import ensure_school_profile

GRADES = "/api/demo/v1/grades/"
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
    MEDIA_ROOT="/tmp/gojo-test-media-grades",
    CELERY_BROKER_URL="",
    REDIS_URL="",
    STORAGES={
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {
                "location": "/tmp/gojo-test-media-grades",
                "base_url": "/media/",
            },
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    },
)
class GradebookTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.principal = _person("principal.grades@gojo.test", "principal")
        self.teacher = _person("teacher.grades@gojo.test", "teacher")
        self.teacher_other = _person("teacher.other.grades@gojo.test", "teacher")
        self.paynesville = Campus.objects.get(code="paynesville")
        self.classroom = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 6",
            section_name="A",
        )
        self.math = Subject.objects.get(code="mathematics")
        self.english = Subject.objects.get(code="english-language")
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom,
            subject=self.math,
            defaults={"teacher": self.teacher},
        )
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom,
            subject=self.english,
            defaults={"teacher": self.teacher_other},
        )
        self.classroom.homeroom_teacher = self.teacher
        self.classroom.save(update_fields=["homeroom_teacher"])
        self.periods = {
            row.code: row
            for row in MarkingPeriod.objects.filter(
                academic_year=self.classroom.academic_year
            )
        }
        self.config = SchoolConfig.objects.get()

    def _enroll(self, name):
        body = {
            "full_name": name,
            "campus_id": str(self.paynesville.pk),
            "classroom_id": str(self.classroom.pk),
            "date_of_birth": "2014-05-01",
            "gender": "female",
        }
        response = self.client.post(
            STUDENTS,
            data=body,
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(response.status_code, 201, response.content)
        return Student.objects.get(pk=response.json()["id"])

    def _save(self, user, role, period_code, entries, subject=None):
        subject = subject or self.math
        return self.client.post(
            f"{GRADES}sheet/",
            data={
                "classroom_id": str(self.classroom.pk),
                "subject_id": str(subject.pk),
                "marking_period_id": str(self.periods[period_code].pk),
                "entries": entries,
            },
            content_type="application/json",
            **_auth(user, role),
        )

    def _sheet(self, user, role, period_code="P1", subject=None):
        subject = subject or self.math
        return self.client.get(
            f"{GRADES}sheet/",
            {
                "classroom_id": str(self.classroom.pk),
                "subject_id": str(subject.pk),
                "marking_period_id": str(self.periods[period_code].pk),
            },
            **_auth(user, role),
        )

    def test_semester_and_yearly_golden_60_40(self):
        # (88+91+89)/3 = 89.333... * 0.6 + 90 * 0.4 = 53.6 + 36 = 89.6
        sem1 = semester_average(
            {
                "P1": Decimal("88"),
                "P2": Decimal("91"),
                "P3": Decimal("89"),
                "SEM1_EXAM": Decimal("90"),
            },
            ("P1", "P2", "P3", "SEM1_EXAM"),
            Decimal("60.00"),
            Decimal("40.00"),
        )
        self.assertEqual(sem1, Decimal("89.60"))
        # (87+90+92)/3 = 89.666... * 0.6 + 91 * 0.4 = 53.8 + 36.4 = 90.2
        sem2 = semester_average(
            {
                "P4": Decimal("87"),
                "P5": Decimal("90"),
                "P6": Decimal("92"),
                "SEM2_EXAM": Decimal("91"),
            },
            ("P4", "P5", "P6", "SEM2_EXAM"),
            Decimal("60.00"),
            Decimal("40.00"),
        )
        self.assertEqual(sem2, Decimal("90.20"))
        self.assertEqual(yearly_average(sem1, sem2), Decimal("89.90"))

    def test_semester_golden_custom_weights(self):
        # period mean 80, exam 100, weights 50/50 -> 90.00
        sem1 = semester_average(
            {
                "P1": Decimal("80"),
                "P2": Decimal("80"),
                "P3": Decimal("80"),
                "SEM1_EXAM": Decimal("100"),
            },
            ("P1", "P2", "P3", "SEM1_EXAM"),
            Decimal("50.00"),
            Decimal("50.00"),
        )
        self.assertEqual(sem1, Decimal("90.00"))

    def test_partial_semester_uses_entered_components_only(self):
        # Only P1=90 under 60/40: averages entered component (90.00), not 18.00
        sem1 = semester_average(
            {"P1": Decimal("90")},
            ("P1", "P2", "P3", "SEM1_EXAM"),
            Decimal("60.00"),
            Decimal("40.00"),
        )
        self.assertEqual(sem1, Decimal("90.00"))
        self.assertIsNone(yearly_average(sem1, None))

    def test_competition_ranks(self):
        self.assertEqual(
            competition_ranks([Decimal("90"), Decimal("0"), Decimal("0")]),
            [1, 2, 2],
        )
        self.assertEqual(
            competition_ranks([Decimal("90"), Decimal("85"), Decimal("85"), Decimal("70")]),
            [1, 2, 2, 4],
        )

    def test_score_out_of_range_rejected(self):
        student = self._enroll("Princess Flomo")
        bad = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(student.pk), "score": "101"}],
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("score", bad.json()["fields"])

    def test_teacher_cannot_write_unassigned_subject(self):
        student = self._enroll("Princess Flomo")
        response = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(student.pk), "score": "88"}],
            subject=self.english,
        )
        self.assertEqual(response.status_code, 403)

    def test_locked_period_rejects_teacher_and_allows_principal_after_unlock(self):
        student = self._enroll("Princess Flomo")
        first = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(student.pk), "score": "88.00"}],
        )
        self.assertEqual(first.status_code, 200, first.content)

        period = self.periods["P1"]
        lock = self.client.post(
            f"{GRADES}periods/{period.pk}/lock/",
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(lock.status_code, 200)
        self.assertTrue(lock.json()["is_locked"])

        blocked = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(student.pk), "score": "90.00"}],
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["code"], "period_locked")

        unlock = self.client.post(
            f"{GRADES}periods/{period.pk}/unlock/",
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(unlock.status_code, 200)
        self.assertFalse(unlock.json()["is_locked"])

        edited = self._save(
            self.principal,
            "principal",
            "P1",
            [{"student_id": str(student.pk), "score": "91.00", "teacher_remark": "Retake"}],
        )
        self.assertEqual(edited.status_code, 200, edited.content)
        event = AuditEvent.objects.filter(
            module="gradebook",
            action="grade_update",
        ).order_by("-created_at").first()
        self.assertIsNotNone(event)
        self.assertEqual(event.before_json["score"], 88.0)
        self.assertEqual(event.after_json["score"], 91.0)

    def test_sheet_save_builds_summaries_and_defers_status(self):
        a = self._enroll("Princess Flomo")
        b = self._enroll("Emmanuel Morris")
        response = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(a.pk), "score": "90"}],
        )
        self.assertEqual(response.status_code, 200, response.content)
        row_a = next(row for row in response.json()["rows"] if row["student_id"] == str(a.pk))
        row_b = next(row for row in response.json()["rows"] if row["student_id"] == str(b.pk))
        self.assertEqual(row_a["subject_sem1_avg"], 90.0)
        self.assertIsNone(row_a["subject_yearly_avg"])
        self.assertEqual(row_a["subject_standing"], "Honor Roll")
        self.assertEqual(row_a["subject_rank"], 1)
        self.assertIsNone(row_b["subject_standing"])
        self.assertIsNone(row_b["subject_rank"])
        self.assertIsNone(row_a["class_standing"])
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(a.status, Student.Status.ACTIVE)
        self.assertEqual(b.status, Student.Status.ACTIVE)

        for code, score in (
            ("P2", "90"),
            ("P3", "90"),
            ("SEM1_EXAM", "90"),
            ("P4", "90"),
            ("P5", "90"),
            ("P6", "90"),
            ("SEM2_EXAM", "90"),
        ):
            saved = self._save(
                self.teacher,
                "teacher",
                code,
                [{"student_id": str(a.pk), "score": score}],
            )
            self.assertEqual(saved.status_code, 200, saved.content)

        sheet = self._sheet(self.teacher, "teacher", "SEM2_EXAM")
        self.assertEqual(sheet.status_code, 200)
        row_a = next(row for row in sheet.json()["rows"] if row["student_id"] == str(a.pk))
        self.assertEqual(row_a["subject_yearly_avg"], 90.0)
        self.assertEqual(row_a["class_standing"], "Honor Roll")
        a.refresh_from_db()
        self.assertEqual(a.status, Student.Status.HONOR_ROLL)
        self.assertTrue(
            AuditEvent.objects.filter(
                module="gradebook",
                action="status_change",
                entity_id=str(a.pk),
            ).exists()
        )

    def test_parent_sees_stored_rank(self):
        a = self._enroll("Princess Flomo")
        b = self._enroll("Emmanuel Morris")
        parent = _person("parent.grades@gojo.test", "parent")
        from demo.models import GuardianProfile, StudentGuardianLink

        guardian = GuardianProfile.objects.create(
            full_name="Helena Flomo",
            phone="+231775550101",
            user=parent,
        )
        StudentGuardianLink.objects.create(
            student=a,
            guardian=guardian,
            relationship="mother",
            is_primary=True,
        )
        self._save(
            self.teacher,
            "teacher",
            "P1",
            [
                {"student_id": str(a.pk), "score": "90"},
                {"student_id": str(b.pk), "score": "70"},
            ],
        )
        sheet = self._sheet(parent, "parent", "P1")
        self.assertEqual(sheet.status_code, 200)
        self.assertEqual(len(sheet.json()["rows"]), 1)
        self.assertEqual(sheet.json()["rows"][0]["subject_rank"], 1)
        self.assertEqual(sheet.json()["rows"][0]["student_id"], str(a.pk))

    def test_semester_lock_and_if_unmatched_since_conflict(self):
        student = self._enroll("Princess Flomo")
        saved = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(student.pk), "score": "85.00"}],
        )
        self.assertEqual(saved.status_code, 200)
        entry = GradeEntry.objects.get(student=student, marking_period=self.periods["P1"])
        stale_ts = (entry.updated_at.replace(microsecond=0)).isoformat()
        # Bump entry updated_at by saving a newer score
        updated = self._save(
            self.teacher,
            "teacher",
            "P1",
            [{"student_id": str(student.pk), "score": "88.00"}],
        )
        self.assertEqual(updated.status_code, 200)
        conflict = self.client.post(
            f"{GRADES}sheet/",
            data={
                "classroom_id": str(self.classroom.pk),
                "subject_id": str(self.math.pk),
                "marking_period_id": str(self.periods["P1"].pk),
                "entries": [{"student_id": str(student.pk), "score": "86.00"}],
            },
            content_type="application/json",
            HTTP_IF_UNMATCHED_SINCE=stale_ts,
            **_auth(self.teacher, "teacher"),
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["code"], "SYNC_CONFLICT")
        self.assertIn("server_record", conflict.json())

        sem_lock = self.client.post(
            f"{GRADES}semesters/1/lock/",
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(sem_lock.status_code, 200)
        self.assertTrue(all(p["is_locked"] for p in sem_lock.json()["periods"]))
        sem_unlock = self.client.post(
            f"{GRADES}semesters/1/unlock/",
            data={},
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(sem_unlock.status_code, 200)
        self.assertTrue(all(not p["is_locked"] for p in sem_unlock.json()["periods"]))
