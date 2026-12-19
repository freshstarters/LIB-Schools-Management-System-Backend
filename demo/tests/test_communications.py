"""Tests for Announcements, SMS Wallet, fail-closed dispatch, and Parent Inquiries."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import NotificationLog, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    Announcement,
    Campus,
    GuardianProfile,
    ParentInquiry,
    SmsWallet,
    SmsWalletTransaction,
    Student,
    StudentGuardianLink,
)
from demo.tasks import dispatch_announcement_notifications, publish_due_announcements


def _user(email, role, name="Staff"):
    user = User.objects.create_user(
        email,
        "Correct-horse-battery-9",
        app_scope=User.AppScope.DEMO,
        display_name=name,
        is_active=True,
    )
    RoleMembership.objects.create(user=user, role=role)
    return user


def _mock_sms_ok():
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b'{"status":"success","data":[{"id":"ark-1"}]}'
    resp.json.return_value = {"status": "success", "data": [{"id": "ark-1"}]}
    return resp


class CommunicationsTests(TestCase):
    def setUp(self):
        self.principal = _user("principal@gojo.test", RoleMembership.Role.PRINCIPAL, "Principal")
        self.bursar = _user("bursar@gojo.test", RoleMembership.Role.BUSINESS_MANAGER, "Bursar")
        self.teacher = _user("teacher@gojo.test", RoleMembership.Role.TEACHER, "Teacher")
        self.parent_user = _user("parent@gojo.test", RoleMembership.Role.PARENT, "Helena Flomo")

        self.campus, _ = Campus.objects.get_or_create(
            code="sinkor",
            defaults={"name": "Sinkor Main"},
        )
        self.student = Student.objects.create(
            student_code="GJ-001",
            full_name="Kollie Flomo",
            campus=self.campus,
            date_of_birth=date(2012, 5, 10),
            gender=Student.Gender.MALE,
        )
        self.consented_guardian = GuardianProfile.objects.create(
            user=self.parent_user,
            full_name="Helena Flomo",
            phone="+231775550101",
            email="parent@gojo.test",
            sms_consent=True,
            email_consent=True,
        )
        self.opted_out_guardian = GuardianProfile.objects.create(
            full_name="Sarah Mulbah",
            phone="+231775550105",
            email="sarah@gojo.test",
            sms_consent=False,
            email_consent=True,
        )
        StudentGuardianLink.objects.create(
            student=self.student,
            guardian=self.consented_guardian,
            relationship=StudentGuardianLink.Relationship.MOTHER,
            is_primary=True,
        )
        self.wallet = SmsWallet.objects.create(
            singleton=True,
            balance_lrd=Decimal("100.00"),
            unit_cost_lrd=Decimal("15.00"),
            sender_id="",
        )

    def _auth(self, user, role):
        return {"HTTP_AUTHORIZATION": bearer_for(user, role)}

    @override_settings(SMS_PROVIDER="", SMS_API_KEY="", SMS_SENDER_ID="")
    def test_sms_only_publish_fails_closed_without_draining_wallet(self):
        created = self.client.post(
            "/api/demo/v1/announcements/",
            {
                "title": "Urgent PTA SMS",
                "body": "Please come tomorrow morning.",
                "audience_type": "parents_only",
                "channels": ["SMS"],
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(created.status_code, 201, created.content)
        ann_id = created.json()["id"]

        published = self.client.post(
            f"/api/demo/v1/announcements/{ann_id}/publish/",
            {},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.principal, "principal"),
        )
        self.assertEqual(published.status_code, 503, published.content)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance_lrd, Decimal("100.00"))
        ann = Announcement.objects.get(pk=ann_id)
        self.assertEqual(ann.status, Announcement.Status.DRAFT)
        logs = NotificationLog.objects.filter(
            channel=NotificationLog.Channel.SMS,
            reference_id=ann_id,
        )
        self.assertEqual(logs.count(), 1)
        self.assertEqual(logs.get().status, NotificationLog.Status.UNCONFIGURED)

    @override_settings(
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="ark-key",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_insufficient_wallet_balance_returns_400_before_dispatch(self):
        self.wallet.balance_lrd = Decimal("5.00")
        self.wallet.save(update_fields=["balance_lrd"])
        created = self.client.post(
            "/api/demo/v1/announcements/",
            {
                "title": "Exam Alert",
                "body": "Period 2 exams start Monday.",
                "audience_type": "parents_only",
                "channels": ["IN_APP", "SMS"],
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.principal, "principal"),
        )
        ann_id = created.json()["id"]
        with patch("core.integrations.sms_adapter.requests.post") as mocked_post:
            published = self.client.post(
                f"/api/demo/v1/announcements/{ann_id}/publish/",
                {},
                content_type="application/json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self._auth(self.principal, "principal"),
            )
        self.assertEqual(published.status_code, 400, published.content)
        self.assertEqual(published.json()["code"], "insufficient_sms_balance")
        mocked_post.assert_not_called()
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance_lrd, Decimal("5.00"))

    @override_settings(
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="ark-key",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_publish_and_dispatch_excludes_non_consented_and_debits_wallet(self):
        created = self.client.post(
            "/api/demo/v1/announcements/",
            {
                "title": "PTA Notice",
                "body": "Meeting at 9 AM.",
                "audience_type": "parents_only",
                "channels": ["IN_APP", "SMS"],
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.principal, "principal"),
        )
        ann_id = created.json()["id"]
        fake_task = MagicMock()
        fake_task.delay.side_effect = dispatch_announcement_notifications
        with (
            patch("demo.tasks.dispatch_announcement_notifications", fake_task),
            patch(
                "core.integrations.sms_adapter.requests.post",
                return_value=_mock_sms_ok(),
            ) as mocked_post,
            self.captureOnCommitCallbacks(execute=True),
        ):
            published = self.client.post(
                f"/api/demo/v1/announcements/{ann_id}/publish/",
                {},
                content_type="application/json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                **self._auth(self.principal, "principal"),
            )
        self.assertEqual(published.status_code, 200, published.content)
        self.assertEqual(mocked_post.call_count, 1)
        sent_recipient = mocked_post.call_args.kwargs["json"]["recipients"][0]
        self.assertEqual(sent_recipient, "+231775550101")
        self.assertFalse(
            NotificationLog.objects.filter(recipient="+231775550105").exists()
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance_lrd, Decimal("85.00"))
        self.assertTrue(
            SmsWalletTransaction.objects.filter(
                transaction_type=SmsWalletTransaction.TransactionType.DISPATCH_DEBIT,
                amount_lrd=Decimal("15.00"),
            ).exists()
        )

    @override_settings(
        SMS_PROVIDER="arkesel",
        SMS_API_KEY="ark-key",
        SMS_SENDER_ID="GOJOINST",
    )
    def test_dispatch_refunds_wallet_when_provider_fails(self):
        ann = Announcement.objects.create(
            title="Weather Notice",
            body="School opens at 9 AM.",
            audience_type=Announcement.AudienceType.PARENTS_ONLY,
            channels=[Announcement.Channel.SMS],
            status=Announcement.Status.PUBLISHED,
            published_by=self.principal,
        )
        self.wallet.balance_lrd = Decimal("85.00")
        self.wallet.save(update_fields=["balance_lrd"])
        bad_resp = MagicMock()
        bad_resp.status_code = 500
        with patch("core.integrations.sms_adapter.requests.post", return_value=bad_resp):
            dispatch_announcement_notifications(str(ann.pk), "15.00", 1)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance_lrd, Decimal("100.00"))
        self.assertTrue(
            SmsWalletTransaction.objects.filter(
                transaction_type=SmsWalletTransaction.TransactionType.REFUND,
                amount_lrd=Decimal("15.00"),
            ).exists()
        )

    def test_wallet_topup_and_rbac(self):
        denied = self.client.post(
            "/api/demo/v1/sms-wallet/topup/",
            {"amount_lrd": 5000, "payment_method": "cash", "reference": "CASH-1"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.teacher, "teacher"),
        )
        self.assertEqual(denied.status_code, 403)

        topup = self.client.post(
            "/api/demo/v1/sms-wallet/topup/",
            {
                "amount_lrd": 5000,
                "payment_method": "lonestar_mtn_momo",
                "reference": "MOMO-5000",
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.bursar, "business_manager"),
        )
        self.assertEqual(topup.status_code, 200, topup.content)
        self.assertEqual(topup.json()["balance_lrd"], 5100.0)

    def test_scheduled_due_announcement_auto_publishes(self):
        ann = Announcement.objects.create(
            title="Scheduled Notice",
            body="Campus assembly tomorrow.",
            audience_type=Announcement.AudienceType.ALL_CAMPUS,
            channels=[Announcement.Channel.IN_APP],
            status=Announcement.Status.SCHEDULED,
            scheduled_for=timezone.now() - timedelta(minutes=5),
            created_by=self.principal,
        )
        res = publish_due_announcements()
        self.assertEqual(res["published"], 1)
        ann.refresh_from_db()
        self.assertEqual(ann.status, Announcement.Status.PUBLISHED)

    def test_parent_inquiry_lifecycle_and_role_routing(self):
        created = self.client.post(
            "/api/demo/v1/inquiries/",
            {
                "category": "fees_clearance",
                "subject": "Tuition Balance Question",
                "body": "Please confirm my MoMo receipt.",
                "student_id": str(self.student.pk),
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.parent_user, "parent"),
        )
        self.assertEqual(created.status_code, 201, created.content)
        inq_id = created.json()["id"]

        bursar_list = self.client.get(
            "/api/demo/v1/inquiries/",
            **self._auth(self.bursar, "business_manager"),
        )
        self.assertEqual(bursar_list.status_code, 200)
        self.assertEqual(bursar_list.json()["unread_count"], 1)

        teacher_list = self.client.get(
            "/api/demo/v1/inquiries/",
            **self._auth(self.teacher, "teacher"),
        )
        self.assertEqual(teacher_list.status_code, 200)
        self.assertEqual(teacher_list.json()["count"], 0)

        reply = self.client.post(
            f"/api/demo/v1/inquiries/{inq_id}/replies/",
            {"body": "Confirmed, your receipt has been posted."},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self._auth(self.bursar, "business_manager"),
        )
        self.assertEqual(reply.status_code, 201, reply.content)
        inq = ParentInquiry.objects.get(pk=inq_id)
        self.assertFalse(inq.is_unread_by_staff)
        self.assertEqual(inq.status, ParentInquiry.Status.IN_REVIEW)
        self.assertEqual(inq.staff_reply, "Confirmed, your receipt has been posted.")
        self.assertEqual(inq.replied_by_id, self.bursar.pk)
