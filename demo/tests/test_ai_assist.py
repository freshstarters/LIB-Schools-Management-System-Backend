"""Tests for fail-closed AI Assist endpoint, role scoping, PII minimization, and audit logging."""

import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core.integrations.ai_adapter import AiCompletionResult
from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AttendanceRecord,
    AttendanceSession,
    Campus,
    Classroom,
    GradeLevel,
    GuardianProfile,
    SchoolConfig,
    Student,
    StudentGuardianLink,
    StudentInvoice,
    TermSummary,
)
from demo.service.school_service import ensure_school_profile

AI_ASSIST_URL = "/api/demo/v1/ai/assist/"


def _person(email, role, name=None):
    user = User.objects.create_user(
        email,
        "password-123",
        app_scope=User.AppScope.DEMO,
        display_name=name or email,
    )
    RoleMembership.objects.create(user=user, role=role)
    return user


@override_settings(
    AI_PROVIDER="",
    AI_API_KEY="",
    AI_MODEL="",
    AI_RATE_LIMIT="20/hour",
)
class AiAssistTests(TestCase):
    def setUp(self):
        cache.clear()
        ensure_school_profile()
        config = SchoolConfig.objects.select_related(
            "academic_year",
            "active_marking_period",
        ).first()
        self.campus = Campus.objects.get(code="sinkor")
        self.year = config.academic_year
        grade_10 = GradeLevel.objects.get(name="Grade 10")
        grade_11 = GradeLevel.objects.get(name="Grade 11")

        self.principal = _person("principal.ai@gojo.test", RoleMembership.Role.PRINCIPAL, "Dr. Kollie")
        self.bursar = _person("bursar.ai@gojo.test", RoleMembership.Role.BUSINESS_MANAGER, "J. Freeman")
        self.teacher = _person("teacher.ai@gojo.test", RoleMembership.Role.TEACHER, "G. Johnson")
        self.parent = _person("parent.ai@gojo.test", RoleMembership.Role.PARENT, "M. Flomo")
        self.support = _person("support.ai@gojo.test", RoleMembership.Role.SUPPORT_STAFF, "S. Dolo")

        self.class_a = Classroom.objects.create(
            campus=self.campus,
            academic_year=self.year,
            grade_level=grade_10,
            section_name="A",
            homeroom_teacher=self.teacher,
        )
        self.class_b = Classroom.objects.create(
            campus=self.campus,
            academic_year=self.year,
            grade_level=grade_11,
            section_name="B",
        )

        self.student_a = Student.objects.create(
            student_code="GJS-2026-901",
            full_name="Secret Student Alpha",
            date_of_birth=date(2009, 5, 10),
            campus=self.campus,
            current_classroom=self.class_a,
            status=Student.Status.AT_RISK,
        )
        self.student_b = Student.objects.create(
            student_code="GJS-2026-902",
            full_name="Secret Student Beta",
            date_of_birth=date(2008, 8, 15),
            campus=self.campus,
            current_classroom=self.class_b,
            status=Student.Status.ACTIVE,
        )

        guardian = GuardianProfile.objects.create(
            full_name="Secret Guardian Alpha",
            phone="+231770001122",
            email="secret.guardian@example.test",
        )
        StudentGuardianLink.objects.create(
            student=self.student_a,
            guardian=guardian,
            relationship="Mother",
            is_primary=True,
        )

        TermSummary.objects.create(
            student=self.student_a,
            classroom=self.class_a,
            sem1_avg=Decimal("61.50"),
            standing=TermSummary.Standing.FAIL,
        )

        StudentInvoice.objects.create(
            student=self.student_b,
            academic_year=self.year,
            total_lrd=Decimal("45000.00"),
            paid_lrd=Decimal("10000.00"),
            balance_lrd=Decimal("35000.00"),
            status=StudentInvoice.Status.PARTIAL,
        )

        session_a = AttendanceSession.objects.create(
            classroom=self.class_a,
            date=timezone.localdate(),
            locked_at=timezone.now(),
        )
        AttendanceRecord.objects.create(
            session=session_a,
            student=self.student_a,
            status=AttendanceRecord.Status.ABSENT,
        )

    def _auth(self, user, role):
        return {"HTTP_AUTHORIZATION": bearer_for(user, role)}

    def test_unconfigured_returns_503_and_logs_audit_event(self):
        status_resp = self.client.get(AI_ASSIST_URL, **self._auth(self.teacher, "teacher"))
        self.assertEqual(status_resp.status_code, 200)
        self.assertFalse(status_resp.json()["configured"])

        resp = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps({"action_type": "daily_briefing"}),
            content_type="application/json",
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(resp.status_code, 503)
        body = resp.json()
        self.assertEqual(body["code"], "ai_not_configured")
        self.assertIn("not configured", body["detail"].lower())

        audit = AuditEvent.objects.filter(app_scope="demo", module="ai").first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.actor_id, self.principal.pk)
        self.assertEqual(audit.after_json["status"], "unconfigured")
        self.assertEqual(audit.after_json["tokens_used"], 0)

    def test_disallowed_roles_receive_403(self):
        for user, role in ((self.parent, "parent"), (self.support, "support_staff")):
            resp = self.client.post(
                AI_ASSIST_URL,
                data=json.dumps({"action_type": "daily_briefing"}),
                content_type="application/json",
                **self._auth(user, role),
            )
            self.assertEqual(resp.status_code, 403)

    @override_settings(AI_PROVIDER="gemini", AI_API_KEY="gem-key", AI_MODEL="gemini-2.5-flash")
    @patch("demo.service.ai_context_service.generate_completion")
    def test_principal_briefing_logs_metadata_and_strips_pii(self, mock_gen):
        mock_gen.return_value = AiCompletionResult(
            text="Daily briefing: 1 student flagged (GJS-2026-901).",
            provider="gemini",
            model="gemini-2.5-flash",
            input_tokens=110,
            output_tokens=25,
            total_tokens=135,
            latency_ms=412,
        )
        resp = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps({"action_type": "daily_briefing", "prompt": "Focus on arrears"}),
            content_type="application/json",
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertEqual(data["tokens_used"], 135)
        self.assertEqual(data["latency_ms"], 412)
        self.assertEqual(data["scope_role"], "principal")

        system_prompt = mock_gen.call_args.kwargs["system_prompt"]
        self.assertIn("GJS-2026-901", system_prompt)
        self.assertIn("finance_summary", system_prompt)
        self.assertIn("35000.0", system_prompt)
        self.assertNotIn("Secret Student Alpha", system_prompt)
        self.assertNotIn("Secret Guardian Alpha", system_prompt)
        self.assertNotIn("+231770001122", system_prompt)
        self.assertNotIn("secret.guardian@example.test", system_prompt)

        audit = AuditEvent.objects.filter(app_scope="demo", module="ai").first()
        self.assertEqual(audit.after_json["status"], "completed")
        self.assertEqual(audit.after_json["tokens_used"], 135)
        self.assertEqual(audit.after_json["latency_ms"], 412)
        self.assertNotIn("Focus on arrears", json.dumps(audit.after_json))

    @override_settings(AI_PROVIDER="openai", AI_API_KEY="sk-key", AI_MODEL="gpt-4o-mini")
    @patch("demo.service.ai_context_service.generate_completion")
    def test_teacher_receives_only_assigned_class_context_never_finance(self, mock_gen):
        mock_gen.return_value = AiCompletionResult(
            text="10-A has 1 student below pass mark (GJS-2026-901).",
            provider="openai",
            model="gpt-4o-mini",
            input_tokens=80,
            output_tokens=20,
            total_tokens=100,
            latency_ms=250,
        )
        resp = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps({"action_type": "at_risk_summary"}),
            content_type="application/json",
            **self._auth(self.teacher, "teacher"),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        system_prompt = mock_gen.call_args.kwargs["system_prompt"]
        self.assertIn("assigned_classrooms_only", system_prompt)
        self.assertIn("Grade 10A", system_prompt)
        self.assertNotIn("Grade 11B", system_prompt)
        self.assertNotIn("GJS-2026-902", system_prompt)
        self.assertNotIn("finance_summary", system_prompt)
        self.assertNotIn("35000", system_prompt)

    @override_settings(AI_PROVIDER="anthropic", AI_API_KEY="ant-key", AI_MODEL="claude-3-5-haiku-latest")
    @patch("demo.service.ai_context_service.generate_completion")
    def test_business_manager_has_finance_and_cannot_run_at_risk(self, mock_gen):
        mock_gen.return_value = AiCompletionResult(
            text="Outstanding LRD 35,000.00.",
            provider="anthropic",
            model="claude-3-5-haiku-latest",
            input_tokens=60,
            output_tokens=15,
            total_tokens=75,
            latency_ms=300,
        )
        denied = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps({"action_type": "at_risk_summary"}),
            content_type="application/json",
            **self._auth(self.bursar, "business_manager"),
        )
        self.assertEqual(denied.status_code, 403)

        ok = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps({"action_type": "daily_briefing"}),
            content_type="application/json",
            **self._auth(self.bursar, "business_manager"),
        )
        self.assertEqual(ok.status_code, 200)
        system_prompt = mock_gen.call_args.kwargs["system_prompt"]
        self.assertIn("finance_summary", system_prompt)
        self.assertNotIn("at_risk_summary", system_prompt)
        self.assertNotIn("attendance_today", system_prompt)

    @override_settings(AI_PROVIDER="gemini", AI_API_KEY="gem-key", AI_MODEL="gemini-2.5-flash")
    @patch("demo.service.ai_context_service.generate_completion")
    def test_history_cap_and_sms_segment_metadata(self, mock_gen):
        mock_gen.return_value = AiCompletionResult(
            text="Dear Parents, please clear Term 1 tuition balance by Friday. Thank you.",
            provider="gemini",
            model="gemini-2.5-flash",
            input_tokens=50,
            output_tokens=18,
            total_tokens=68,
            latency_ms=190,
        )
        ok = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps({"action_type": "draft_parent_notice", "sms_mode": True}),
            content_type="application/json",
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["sms_segments"], 1)

        too_many_turns = [{"role": "user" if i % 2 == 0 else "assistant", "content": "hi"} for i in range(7)]
        bad = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps(
                {
                    "action_type": "custom_query",
                    "prompt": "One more",
                    "history": too_many_turns,
                }
            ),
            content_type="application/json",
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(bad.status_code, 400)

    @override_settings(AI_PROVIDER="gemini", AI_API_KEY="gem-key", AI_MODEL="gemini-2.5-flash")
    @patch("demo.service.ai_context_service.generate_completion")
    def test_gojo_context_includes_leadership_domains_and_pane(self, mock_gen):
        status_resp = self.client.get(AI_ASSIST_URL, **self._auth(self.principal, "principal"))
        self.assertEqual(status_resp.status_code, 200)
        self.assertEqual(status_resp.json()["assistant_name"], "Gojo")

        mock_gen.return_value = AiCompletionResult(
            text="The Principal is Dr. Kollie.",
            provider="gemini",
            model="gemini-2.5-flash",
            input_tokens=40,
            output_tokens=10,
            total_tokens=50,
            latency_ms=120,
        )
        resp = self.client.post(
            AI_ASSIST_URL,
            data=json.dumps(
                {
                    "action_type": "custom_query",
                    "prompt": "Who is the principal?",
                    "pane": "fees",
                }
            ),
            content_type="application/json",
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        system_prompt = mock_gen.call_args.kwargs["system_prompt"]
        self.assertIn("Dr. Kollie", system_prompt)
        self.assertIn("school_leadership", system_prompt)
        self.assertIn("library_summary", system_prompt)
        self.assertIn("transport_summary", system_prompt)
        self.assertIn("communications_summary", system_prompt)
        self.assertIn('"active_pane":"fees"', system_prompt)
