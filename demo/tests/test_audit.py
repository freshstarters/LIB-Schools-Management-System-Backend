"""Tests for immutable AuditEvent engine, role-scoped audit API, and security event logging."""

from django.test import TestCase
from rest_framework.test import APIClient

from core.models import AuditEvent, RoleMembership, TenantSchool, User
from core.service.audit_service import mask_identifier, write_audit_event
from core.service.auth import start_session
from demo.service.school_service import ensure_school_profile


class AuditLogTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        self.client = APIClient()
        self.principal = User.objects.create_user(
            email="principal.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="Satoru Gojo",
        )
        RoleMembership.objects.create(user=self.principal, role=RoleMembership.Role.PRINCIPAL)

        self.registrar = User.objects.create_user(
            email="registrar.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="Beatrice Toe",
        )
        RoleMembership.objects.create(user=self.registrar, role=RoleMembership.Role.REGISTRAR)

        self.bursar = User.objects.create_user(
            email="bursar.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="Joseph Freeman",
        )
        RoleMembership.objects.create(
            user=self.bursar, role=RoleMembership.Role.BUSINESS_MANAGER
        )

        self.teacher = User.objects.create_user(
            email="teacher.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="Grace Johnson",
        )
        RoleMembership.objects.create(user=self.teacher, role=RoleMembership.Role.TEACHER)

        self.vp_student = User.objects.create_user(
            email="vpsa.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="VP Student Affairs",
        )
        RoleMembership.objects.create(
            user=self.vp_student, role=RoleMembership.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS
        )

        self.vp_admin = User.objects.create_user(
            email="vpa.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="VP Admin",
        )
        RoleMembership.objects.create(
            user=self.vp_admin, role=RoleMembership.Role.VICE_PRINCIPAL_ADMINISTRATION
        )

    def _auth(self, user):
        access, _raw = start_session(user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")

    def test_audit_event_orm_and_api_immutability(self):
        event = write_audit_event(
            actor=self.principal,
            role="principal",
            app_scope="demo",
            module="finance",
            entity_type="PaymentReceipt",
            entity_id="rcp-1",
            action="voided",
            before_json={"status": "confirmed"},
            after_json={"status": "voided"},
            headline="Voided receipt RCP-1",
        )
        with self.assertRaises(ValueError):
            event.headline = "Tampered"
            event.save()
        with self.assertRaises(ValueError):
            event.delete()
        with self.assertRaises(ValueError):
            AuditEvent.objects.filter(pk=event.pk).update(headline="Tampered")
        with self.assertRaises(ValueError):
            AuditEvent.objects.filter(pk=event.pk).delete()

        # Deleting a User cascades SET_NULL on actor without raising ValueError
        temp_user = User.objects.create_user(
            email="temp.audit@gojo.edu.lr",
            password="Password123!",
            app_scope="demo",
            display_name="Temp",
        )
        temp_event = write_audit_event(
            actor=temp_user,
            role="principal",
            app_scope="demo",
            module="auth",
            entity_type="User",
            entity_id=temp_user.pk,
            action="login_success",
        )
        temp_user.delete()
        temp_event.refresh_from_db()
        self.assertIsNone(temp_event.actor)

        self._auth(self.principal)
        self.assertEqual(self.client.post("/api/demo/v1/audit-logs/", {}).status_code, 405)
        self.assertEqual(self.client.patch("/api/demo/v1/audit-logs/", {}).status_code, 405)
        self.assertEqual(self.client.delete("/api/demo/v1/audit-logs/").status_code, 405)

    def test_role_scoping_on_audit_logs_and_dashboard_headline(self):
        write_audit_event(
            actor=self.bursar,
            role="business_manager",
            app_scope="demo",
            module="finance",
            entity_type="PaymentReceipt",
            entity_id="r-1",
            action="voided",
            headline="Finance voided receipt",
        )
        write_audit_event(
            actor=self.registrar,
            role="registrar",
            app_scope="demo",
            module="gradebook",
            entity_type="MarkingPeriod",
            entity_id="p-1",
            action="period_unlock",
            headline="Unlocked P2",
        )
        write_audit_event(
            actor=self.vp_student,
            role="vice_principal_student_affairs",
            app_scope="demo",
            module="attendance",
            entity_type="AttendanceSession",
            entity_id="a-1",
            action="attendance_unlock",
            headline="Unlocked attendance",
        )
        write_audit_event(
            actor=self.vp_admin,
            role="vice_principal_administration",
            app_scope="demo",
            module="staff",
            entity_type="StaffProfile",
            entity_id="s-1",
            action="role_changed",
            headline="Changed staff role",
        )

        self._auth(self.principal)
        res = self.client.get("/api/demo/v1/audit-logs/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["count"], 4)

        self._auth(self.bursar)
        res = self.client.get("/api/demo/v1/audit-logs/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([r["module"] for r in res.data["results"]], ["finance"])

        self._auth(self.registrar)
        res = self.client.get("/api/demo/v1/audit-logs/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([r["module"] for r in res.data["results"]], ["gradebook"])

        self._auth(self.vp_student)
        res = self.client.get("/api/demo/v1/audit-logs/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([r["module"] for r in res.data["results"]], ["attendance"])

        self._auth(self.vp_admin)
        res = self.client.get("/api/demo/v1/audit-logs/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([r["module"] for r in res.data["results"]], ["staff"])

        self._auth(self.teacher)
        self.assertEqual(self.client.get("/api/demo/v1/audit-logs/").status_code, 403)

    def test_failed_signin_and_settings_and_tenant_provisioning_audit(self):
        self.assertEqual(mask_identifier("satoru@gojo.edu.lr"), "sa***@gojo.edu.lr")
        self.assertEqual(mask_identifier("+231770123456"), "+231***456")

        res = self.client.post(
            "/api/demo/v1/auth/login/",
            {"login": "principal.audit@gojo.edu.lr", "password": "WrongPassword99!"},
            format="json",
        )
        self.assertEqual(res.status_code, 401)
        failed = AuditEvent.objects.filter(app_scope="demo", action="login_failed").first()
        self.assertIsNotNone(failed)
        self.assertNotIn("WrongPassword99!", str(failed.after_json))
        self.assertEqual(failed.after_json["identifier"], "pr***@gojo.edu.lr")

        # Settings update writes diff
        self._auth(self.principal)
        res = self.client.patch(
            "/api/demo/v1/settings/",
            {"lrd_per_usd": "195.00"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        settings_audit = AuditEvent.objects.filter(
            app_scope="demo",
            action="settings_updated",
        ).first()
        self.assertIsNotNone(settings_audit)
        self.assertEqual(settings_audit.after_json["lrd_per_usd"], "195.00")

        # Tenant provisioning in core emits tenant_provisioned
        with self.captureOnCommitCallbacks(execute=True):
            school = TenantSchool.objects.create(slug="test-audit-school", name="Test Audit School")
        prov = AuditEvent.objects.filter(
            app_scope="core",
            action="tenant_provisioned",
            entity_id=str(school.pk),
        ).first()
        self.assertIsNotNone(prov)
