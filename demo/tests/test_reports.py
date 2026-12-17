"""PDF report cards, Senior High transcripts, grade sheets, bulk ZIP exports, score clearing, and matrix tests."""

import io
import uuid
import zipfile
from datetime import date
from unittest.mock import patch

from django.test import TestCase, override_settings

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    Campus,
    ClassSubjectAssignment,
    Classroom,
    ExamClearance,
    GradeEntry,
    GuardianProfile,
    MarkingPeriod,
    ReportExportJob,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    Subject,
    SubjectSummary,
    TermSummary,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile
from demo.tasks import generate_bulk_report_cards

GRADES = "/api/demo/v1/grades/"
REPORTS = "/api/demo/v1/reports/"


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
    return {
        "HTTP_AUTHORIZATION": bearer_for(user, role),
        "HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4()),
    }


@override_settings(
    STORAGE_BACKEND="local",
    DEBUG=True,
    MEDIA_ROOT="/tmp/gojo-test-media-reports",
    CELERY_BROKER_URL="redis://127.0.0.1:6379/0",
    REDIS_URL="redis://127.0.0.1:6379/0",
    STORAGES={
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {
                "location": "/tmp/gojo-test-media-reports",
                "base_url": "/media/",
            },
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    },
)
class ReportsAndMatrixTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.principal = _person("principal.rep@gojo.test", "principal")
        self.registrar = _person("registrar.rep@gojo.test", "registrar")
        self.homeroom_teacher = _person("homeroom.rep@gojo.test", "teacher")
        self.subject_teacher = _person("subject.rep@gojo.test", "teacher")
        self.parent_user = _person("parent.rep@gojo.test", "parent")
        self.student_user = _person("student.rep@gojo.test", "student")

        self.sinkor = Campus.objects.get(code="sinkor")
        self.classroom_g6 = Classroom.objects.filter(
            grade_level__name="Grade 6",
        ).first()
        self.classroom_g6.homeroom_teacher = self.homeroom_teacher
        self.classroom_g6.save(update_fields=["homeroom_teacher"])

        self.classroom_g11 = Classroom.objects.filter(
            grade_level__name="Grade 11",
        ).first()

        self.math = Subject.objects.get(code="mathematics")
        self.english = Subject.objects.get(code="english-language")
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom_g6,
            subject=self.math,
            defaults={"teacher": self.homeroom_teacher},
        )
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom_g6,
            subject=self.english,
            defaults={"teacher": self.subject_teacher},
        )
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom_g11,
            subject=self.math,
            defaults={"teacher": self.homeroom_teacher},
        )

        self.periods = {
            row.code: row
            for row in MarkingPeriod.objects.filter(
                academic_year=self.classroom_g6.academic_year
            )
        }

        self.student_g6 = Student.objects.create(
            student_code="GI-REP-001",
            user=self.student_user,
            full_name="Kolu Flomo",
            campus=self.classroom_g6.campus,
            current_classroom=self.classroom_g6,
            date_of_birth=date(2014, 5, 10),
            gender=Student.Gender.FEMALE,
        )
        guardian = GuardianProfile.objects.create(
            user=self.parent_user,
            full_name="Mary Flomo",
            phone="+231770000111",
        )
        StudentGuardianLink.objects.create(
            student=self.student_g6,
            guardian=guardian,
            relationship="Mother",
            is_primary=True,
        )

        self.student_g11 = Student.objects.create(
            student_code="GI-REP-002",
            full_name="Varney Toe",
            campus=self.classroom_g11.campus,
            current_classroom=self.classroom_g11,
            date_of_birth=date(2009, 3, 22),
            gender=Student.Gender.MALE,
        )

        self.client.post(
            f"{GRADES}sheet/",
            data={
                "classroom_id": str(self.classroom_g6.pk),
                "subject_id": str(self.math.pk),
                "marking_period_id": str(self.periods["P1"].pk),
                "entries": [
                    {
                        "student_id": str(self.student_g6.pk),
                        "score": "88.50",
                        "teacher_remark": "Strong start",
                    }
                ],
            },
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.client.post(
            f"{GRADES}sheet/",
            data={
                "classroom_id": str(self.classroom_g11.pk),
                "subject_id": str(self.math.pk),
                "marking_period_id": str(self.periods["P1"].pk),
                "entries": [{"student_id": str(self.student_g11.pk), "score": "91.00"}],
            },
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )

    def test_clear_score_to_null_is_audited_and_rebuilds_summaries(self):
        res = self.client.post(
            f"{GRADES}sheet/",
            data={
                "classroom_id": str(self.classroom_g6.pk),
                "subject_id": str(self.math.pk),
                "marking_period_id": str(self.periods["P1"].pk),
                "entries": [
                    {"student_id": str(self.student_g6.pk), "score": None, "teacher_remark": ""}
                ],
            },
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(res.status_code, 200)
        self.assertFalse(
            GradeEntry.objects.filter(
                student=self.student_g6,
                subject=self.math,
                marking_period=self.periods["P1"],
            ).exists()
        )
        self.assertFalse(
            SubjectSummary.objects.filter(
                student=self.student_g6, subject=self.math
            ).exists()
        )
        self.assertFalse(
            TermSummary.objects.filter(student=self.student_g6).exists()
        )
        audit = AuditEvent.objects.filter(action="grade_delete").order_by("-created_at").first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.before_json["score"], 88.5)
        self.assertIsNone(audit.after_json["score"])

    def test_all_subjects_matrix_rbac_and_data(self):
        ok = self.client.get(
            f"{GRADES}matrix/?classroom_id={self.classroom_g6.pk}",
            **_auth(self.homeroom_teacher, "teacher"),
        )
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertEqual(len(body["rows"]), 1)
        self.assertEqual(
            body["rows"][0]["subjects"][str(self.math.pk)]["weighted_avg"],
            88.5,
        )

        denied = self.client.get(
            f"{GRADES}matrix/?classroom_id={self.classroom_g6.pk}",
            **_auth(self.subject_teacher, "teacher"),
        )
        self.assertEqual(denied.status_code, 403)

    def test_report_card_pdf_and_clearance_hold_enforcement(self):
        res = self.client.get(
            f"{REPORTS}student/{self.student_g6.pk}/report-card.pdf",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertTrue(res.content.startswith(b"%PDF"))

        config = SchoolConfig.objects.get(singleton=True)
        config.hold_blocks_portal_report_card = True
        config.save(update_fields=["hold_blocks_portal_report_card"])
        ExamClearance.objects.create(
            student=self.student_g6,
            marking_period=config.active_marking_period,
            status=ExamClearance.Status.HOLD,
        )

        parent_blocked = self.client.get(
            f"{REPORTS}student/{self.student_g6.pk}/report-card.pdf",
            **_auth(self.parent_user, "parent"),
        )
        self.assertEqual(parent_blocked.status_code, 403)
        self.assertEqual(parent_blocked.json()["code"], "clearance_hold")

        student_blocked = self.client.get(
            f"{REPORTS}student/{self.student_g6.pk}/report-card.pdf",
            **_auth(self.student_user, "student"),
        )
        self.assertEqual(student_blocked.status_code, 403)

        registrar_ok = self.client.get(
            f"{REPORTS}student/{self.student_g6.pk}/report-card.pdf",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(registrar_ok.status_code, 200)
        self.assertTrue(registrar_ok.content.startswith(b"%PDF"))

    def test_senior_high_transcript_pdf(self):
        res = self.client.get(
            f"{REPORTS}student/{self.student_g11.pk}/transcript.pdf",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.content.startswith(b"%PDF"))

        non_sh = self.client.get(
            f"{REPORTS}student/{self.student_g6.pk}/transcript.pdf",
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(non_sh.status_code, 400)

    def test_class_grade_sheet_csv_and_pdf(self):
        csv_res = self.client.get(
            f"{REPORTS}class/{self.classroom_g6.pk}/grade-sheet.csv?subject_id={self.math.pk}",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("GI-REP-001", csv_res.content.decode("utf-8"))
        self.assertIn("88.5", csv_res.content.decode("utf-8"))

        pdf_res = self.client.get(
            f"{REPORTS}class/{self.classroom_g6.pk}/grade-sheet.pdf",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(pdf_res.status_code, 200)
        self.assertTrue(pdf_res.content.startswith(b"%PDF"))

    def test_bulk_report_cards_celery_task_and_status(self):
        with patch(
            "demo.tasks.generate_bulk_report_cards.delay"
        ) as mocked_delay, self.captureOnCommitCallbacks(execute=True):
            start = self.client.post(
                f"{REPORTS}class/{self.classroom_g6.pk}/bulk-report-cards/",
                data={"scope": "annual"},
                content_type="application/json",
                **_auth(self.principal, "principal"),
            )
            self.assertEqual(start.status_code, 202)
            job_id = start.json()["id"]
        mocked_delay.assert_called_once_with(job_id)

        result = generate_bulk_report_cards(job_id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["processed"], 1)

        status_res = self.client.get(
            f"{REPORTS}jobs/{job_id}/",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(status_res.status_code, 200)
        payload = status_res.json()
        self.assertEqual(payload["status"], "completed")
        self.assertIsNotNone(payload["download_url"])

        job = ReportExportJob.objects.get(pk=job_id)
        with open(f"/tmp/gojo-test-media-reports/{job.storage_key}", "rb") as fh:
            zf = zipfile.ZipFile(io.BytesIO(fh.read()))
            names = zf.namelist()
            self.assertIn("manifest.csv", names)
            self.assertTrue(any(n.endswith(".pdf") for n in names))

        jobs_list = self.client.get(
            f"{REPORTS}jobs/?classroom_id={self.classroom_g6.pk}",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(jobs_list.status_code, 200)
        self.assertEqual(len(jobs_list.json()), 1)
        self.assertEqual(jobs_list.json()[0]["id"], job_id)
        self.assertEqual(jobs_list.json()[0]["status"], "completed")

        parent_denied = self.client.get(
            f"{REPORTS}jobs/",
            **_auth(self.parent_user, "parent"),
        )
        self.assertEqual(parent_denied.status_code, 403)
