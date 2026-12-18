"""Year-end promotion classification, overrides, structure cloning, and batch execution tests."""

from datetime import date
from decimal import Decimal
import uuid

from django.test import TestCase

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AcademicYear,
    Campus,
    ClassSubjectAssignment,
    Classroom,
    GradeLevel,
    PromotionDecision,
    SchoolConfig,
    Student,
    Subject,
    SubjectSummary,
    TermSummary,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

PREVIEW_URL = "/api/demo/v1/promotions/preview/"
EXECUTE_URL = "/api/demo/v1/promotions/execute/"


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


def _auth(user, role, key=None):
    headers = {"HTTP_AUTHORIZATION": bearer_for(user, role)}
    if key is not None:
        headers["HTTP_IDEMPOTENCY_KEY"] = key
    return headers


class PromotionWorkflowTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.campus = Campus.objects.get(code="paynesville")
        self.from_year = AcademicYear.objects.get(label="2026/2027")
        self.to_year = AcademicYear.objects.create(label="2027/2028", is_current=False)
        self.principal = _person("principal.promo@gojo.edu.lr", RoleMembership.Role.PRINCIPAL)
        self.registrar = _person("registrar.promo@gojo.edu.lr", RoleMembership.Role.REGISTRAR)
        self.teacher = _person("teacher.promo@gojo.edu.lr", RoleMembership.Role.TEACHER, self.campus)
        self.bm = _person("bm.promo@gojo.edu.lr", RoleMembership.Role.BUSINESS_MANAGER)

        self.grade_7 = GradeLevel.objects.get(name="Grade 7")
        self.grade_8 = GradeLevel.objects.get(name="Grade 8")
        self.grade_9 = GradeLevel.objects.get(name="Grade 9")
        self.grade_12 = GradeLevel.objects.get(name="Grade 12")

        self.room_7a = Classroom.objects.get(
            campus=self.campus,
            academic_year=self.from_year,
            grade_level=self.grade_7,
            section_name="A",
        )
        self.room_12 = Classroom.objects.filter(
            campus=self.campus,
            academic_year=self.from_year,
            grade_level=self.grade_12,
        ).first()

        self.math = Subject.objects.get(code="mathematics")
        self.english = Subject.objects.get(code="english-language")
        for room in (self.room_7a, self.room_12):
            ClassSubjectAssignment.objects.get_or_create(classroom=room, subject=self.math)
            ClassSubjectAssignment.objects.get_or_create(classroom=room, subject=self.english)

    def _make_student(self, code, name, classroom, yearly_avg, math_avg=None, eng_avg=None):
        student = Student.objects.create(
            student_code=code,
            full_name=name,
            campus=self.campus,
            current_classroom=classroom,
            status=Student.Status.ACTIVE,
            date_of_birth=date(2012, 4, 10),
            gender=Student.Gender.FEMALE,
        )
        if yearly_avg is not None:
            TermSummary.objects.create(
                student=student,
                classroom=classroom,
                yearly_avg=Decimal(str(yearly_avg)),
                standing=(
                    TermSummary.Standing.PASS
                    if Decimal(str(yearly_avg)) >= Decimal("70.00")
                    else TermSummary.Standing.FAIL
                ),
            )
        if math_avg is not None:
            SubjectSummary.objects.create(
                student=student,
                classroom=classroom,
                subject=self.math,
                yearly_avg=Decimal(str(math_avg)),
            )
        if eng_avg is not None:
            SubjectSummary.objects.create(
                student=student,
                classroom=classroom,
                subject=self.english,
                yearly_avg=Decimal(str(eng_avg)),
            )
        return student

    def test_clone_academic_year_structure_is_idempotent_and_audited(self):
        url = f"/api/demo/v1/academic-years/{self.to_year.pk}/clone-structure/"
        first = self.client.post(
            url,
            data={"source_academic_year_id": str(self.from_year.pk)},
            content_type="application/json",
            **_auth(self.registrar, RoleMembership.Role.REGISTRAR, key=str(uuid.uuid4())),
        )
        self.assertEqual(first.status_code, 200)
        body = first.json()
        expected_rooms = Classroom.objects.filter(academic_year=self.from_year).count()
        self.assertEqual(body["classrooms_created"], expected_rooms)
        self.assertEqual(body["total_target_classrooms"], expected_rooms)
        self.assertGreater(body["assignments_created"], 0)

        second = self.client.post(
            url,
            data={"source_academic_year_id": str(self.from_year.pk)},
            content_type="application/json",
            **_auth(self.registrar, RoleMembership.Role.REGISTRAR, key=str(uuid.uuid4())),
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["classrooms_created"], 0)
        self.assertEqual(second.json()["classrooms_existing"], expected_rooms)
        self.assertTrue(
            AuditEvent.objects.filter(
                app_scope="demo",
                action="academic_year_clone_structure",
                entity_id=str(self.to_year.pk),
            ).exists()
        )

    def test_preview_classifies_liberian_promotion_rules(self):
        self.client.post(
            f"/api/demo/v1/academic-years/{self.to_year.pk}/clone-structure/",
            data={},
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=str(uuid.uuid4())),
        )
        s_pass = self._make_student("GJ-P01", "Alice Pass", self.room_7a, "82.00", "80.00", "84.00")
        s_core_fail = self._make_student(
            "GJ-P02", "Bob CoreFail", self.room_7a, "76.00", "62.00", "88.00"
        )
        s_borderline = self._make_student(
            "GJ-P03", "Clara Borderline", self.room_7a, "67.50", "68.00", "67.00"
        )
        s_retain = self._make_student(
            "GJ-P04", "David Retain", self.room_7a, "58.00", "55.00", "60.00"
        )
        s_g12_pass = self._make_student(
            "GJ-P05", "Eva Graduate", self.room_12, "74.00", "75.00", "73.00"
        )
        s_g12_fail = self._make_student(
            "GJ-P06", "Frank G12Fail", self.room_12, "68.00", "65.00", "70.00"
        )

        res = self.client.get(
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}",
            **_auth(self.registrar, RoleMembership.Role.REGISTRAR),
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        by_id = {row["student_id"]: row for row in data["rows"]}

        self.assertEqual(by_id[str(s_pass.pk)]["recommended_outcome"], "promoted")
        self.assertEqual(by_id[str(s_core_fail.pk)]["recommended_outcome"], "probation")
        self.assertEqual(by_id[str(s_core_fail.pk)]["failed_core_subjects"], ["Mathematics"])
        self.assertEqual(by_id[str(s_borderline.pk)]["recommended_outcome"], "probation")
        self.assertEqual(by_id[str(s_retain.pk)]["recommended_outcome"], "retained")
        self.assertEqual(by_id[str(s_g12_pass.pk)]["recommended_outcome"], "graduated")
        self.assertIsNone(by_id[str(s_g12_pass.pk)]["default_to_classroom_id"])
        self.assertEqual(by_id[str(s_g12_fail.pk)]["recommended_outcome"], "retained")

        room_8a = Classroom.objects.get(
            campus=self.campus,
            academic_year=self.to_year,
            grade_level=self.grade_8,
            section_name="A",
        )
        self.assertEqual(by_id[str(s_pass.pk)]["default_to_classroom_id"], str(room_8a.pk))

    def test_override_requires_reason_and_executes_atomically_and_idempotently(self):
        self.client.post(
            f"/api/demo/v1/academic-years/{self.to_year.pk}/clone-structure/",
            data={},
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=str(uuid.uuid4())),
        )
        room_8a = Classroom.objects.get(
            campus=self.campus,
            academic_year=self.to_year,
            grade_level=self.grade_8,
            section_name="A",
        )
        room_9a = Classroom.objects.get(
            campus=self.campus,
            academic_year=self.to_year,
            grade_level=self.grade_9,
            section_name="A",
        )
        s_retain = self._make_student(
            "GJ-E01", "Grace Override", self.room_7a, "61.00", "60.00", "62.00"
        )
        s_skip = self._make_student(
            "GJ-E02", "Henry Skip", self.room_7a, "96.00", "97.00", "95.00"
        )
        s_g12 = self._make_student(
            "GJ-E03", "Irene Grad", self.room_12, "85.00", "84.00", "86.00"
        )

        # Missing override reason must fail validation (400)
        bad = self.client.post(
            EXECUTE_URL,
            data={
                "from_academic_year_id": str(self.from_year.pk),
                "to_academic_year_id": str(self.to_year.pk),
                "decisions": [
                    {
                        "student_id": str(s_retain.pk),
                        "final_outcome": "probation",
                        "to_classroom_id": str(room_8a.pk),
                        "override_reason": "",
                    }
                ],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=str(uuid.uuid4())),
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(PromotionDecision.objects.count(), 0)

        # Valid execution with override, grade-skip, Grade 12 graduation, and active-year switch
        idem_key = str(uuid.uuid4())
        payload = {
            "from_academic_year_id": str(self.from_year.pk),
            "to_academic_year_id": str(self.to_year.pk),
            "set_as_current_year": True,
            "decisions": [
                {
                    "student_id": str(s_retain.pk),
                    "final_outcome": "probation",
                    "to_classroom_id": str(room_8a.pk),
                    "override_reason": "Approved for summer makeup after medical absence.",
                },
                {
                    "student_id": str(s_skip.pk),
                    "final_outcome": "promoted",
                    "to_classroom_id": str(room_9a.pk),
                    "override_reason": "Accelerated double promotion approved by Principal.",
                },
                {
                    "student_id": str(s_g12.pk),
                    "final_outcome": "graduated",
                    "to_classroom_id": None,
                    "override_reason": "",
                },
            ],
        }
        ok = self.client.post(
            EXECUTE_URL,
            data=payload,
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=idem_key),
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["processed_count"], 3)
        self.assertEqual(ok.json()["override_count"], 2)
        self.assertTrue(ok.json()["switched_current_year"])

        s_retain.refresh_from_db()
        s_skip.refresh_from_db()
        s_g12.refresh_from_db()
        self.assertEqual(s_retain.current_classroom_id, room_8a.pk)
        self.assertEqual(s_retain.status, Student.Status.AT_RISK)
        self.assertEqual(s_skip.current_classroom_id, room_9a.pk)
        self.assertEqual(s_skip.status, Student.Status.ACTIVE)
        self.assertIsNone(s_g12.current_classroom_id)
        self.assertEqual(s_g12.status, Student.Status.GRADUATED)

        self.to_year.refresh_from_db()
        self.assertTrue(self.to_year.is_current)
        self.assertEqual(SchoolConfig.objects.first().academic_year_id, self.to_year.pk)

        self.assertEqual(
            AuditEvent.objects.filter(app_scope="demo", action="promotion_override").count(),
            2,
        )

        # Replay with same idempotency key succeeds cleanly
        replay = self.client.post(
            EXECUTE_URL,
            data=payload,
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=idem_key),
        )
        self.assertEqual(replay.status_code, 200)

        # New key on already-promoted student fails with 409 already_promoted
        dup = self.client.post(
            EXECUTE_URL,
            data=payload,
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=str(uuid.uuid4())),
        )
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(dup.json()["code"], "already_promoted")

    def test_teacher_and_business_manager_are_denied(self):
        for user, role in (
            (self.teacher, RoleMembership.Role.TEACHER),
            (self.bm, RoleMembership.Role.BUSINESS_MANAGER),
        ):
            res = self.client.get(
                f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}",
                **_auth(user, role),
            )
            self.assertEqual(res.status_code, 403)

    def test_preview_pagination_search_and_status_filter(self):
        self._make_student("PROMO-01", "Alice Doe", self.room_7a, "84.00", "85.00", "83.00")
        self._make_student("PROMO-02", "Bob Doe", self.room_7a, "67.00", "70.00", "68.00")
        self._make_student("PROMO-03", "Charles Doe", self.room_7a, "55.00", "55.00", "55.00")
        s_g12 = self._make_student("PROMO-04", "Martha Doe", self.room_12, "88.00", "88.00", "88.00")

        url = (
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}"
            f"&page=1&page_size=2"
        )
        page1 = self.client.get(url, **_auth(self.principal, RoleMembership.Role.PRINCIPAL))
        self.assertEqual(page1.status_code, 200)
        body1 = page1.json()
        self.assertEqual(body1["pagination"], {"page": 1, "page_size": 2, "total": 4, "total_pages": 2})
        self.assertEqual(len(body1["rows"]), 2)

        page2 = self.client.get(
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}&page=2&page_size=2",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(page2.status_code, 200)
        body2 = page2.json()
        self.assertEqual(len(body2["rows"]), 2)
        self.assertNotEqual(
            {r["student_id"] for r in body1["rows"]},
            {r["student_id"] for r in body2["rows"]},
        )

        # Clamped page beyond total_pages returns last page
        clamped = self.client.get(
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}&page=99&page_size=2",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(clamped.status_code, 200)
        self.assertEqual(clamped.json()["pagination"]["page"], 2)

        # Search by student name
        searched = self.client.get(
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}&q=Martha&page=1&page_size=50",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(searched.status_code, 200)
        self.assertEqual(searched.json()["pagination"]["total"], 1)
        self.assertEqual(searched.json()["rows"][0]["student_id"], str(s_g12.pk))

        # Execute one student and verify status=pending vs status=decided
        self.client.post(
            EXECUTE_URL,
            data={
                "from_academic_year_id": str(self.from_year.pk),
                "to_academic_year_id": str(self.to_year.pk),
                "decisions": [
                    {
                        "student_id": str(s_g12.pk),
                        "final_outcome": "graduated",
                        "to_classroom_id": None,
                        "override_reason": "",
                    }
                ],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL, key=str(uuid.uuid4())),
        )
        pending = self.client.get(
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}&status=pending&page=1&page_size=50",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(pending.status_code, 200)
        self.assertEqual(pending.json()["pagination"]["total"], 3)
        self.assertTrue(all(not r["already_decided"] for r in pending.json()["rows"]))

        decided = self.client.get(
            f"{PREVIEW_URL}?from_year={self.from_year.pk}&to_year={self.to_year.pk}&status=decided&page=1&page_size=50",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(decided.status_code, 200)
        self.assertEqual(decided.json()["pagination"]["total"], 1)
        self.assertEqual(decided.json()["rows"][0]["student_id"], str(s_g12.pk))
        self.assertTrue(decided.json()["rows"][0]["already_decided"])

        # History endpoint + CSV export
        history = self.client.get(
            "/api/demo/v1/promotions/decisions/",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json()["count"], 1)
        self.assertEqual(history.json()["results"][0]["final_outcome"], "graduated")

        csv_res = self.client.get(
            "/api/demo/v1/promotions/decisions/export.csv",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res["Content-Type"])
        self.assertIn(s_g12.student_code, csv_res.content.decode("utf-8"))

        # Teacher is denied
        self.assertEqual(
            self.client.get(
                "/api/demo/v1/promotions/decisions/",
                **_auth(self.teacher, RoleMembership.Role.TEACHER),
            ).status_code,
            403,
        )
