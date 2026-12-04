"""School Bus Routes, ordered stops, capacity guardrails, and student assignment tests."""

from datetime import date

from django.test import TestCase

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    AcademicYear,
    BusRoute,
    BusStop,
    Campus,
    Classroom,
    GradeLevel,
    GuardianProfile,
    SchoolConfig,
    Student,
    StudentBusAssignment,
    StudentGuardianLink,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

ROUTES_URL = "/api/demo/v1/transport/routes/"
ASSIGNMENTS_URL = "/api/demo/v1/transport/assignments/"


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


class TransportTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()

        self.config = SchoolConfig.objects.select_related("academic_year").get()
        self.year = self.config.academic_year
        self.past_year = AcademicYear.objects.create(
            label="2024-2025",
            is_current=False,
        )
        self.sinkor = Campus.objects.get(code="sinkor")
        self.paynesville = Campus.objects.get(code="paynesville")

        grade_6 = GradeLevel.objects.get(name="Grade 6")
        self.sinkor_class = Classroom.objects.filter(
            campus=self.sinkor, grade_level=grade_6
        ).first()
        self.paynesville_class = Classroom.objects.filter(
            campus=self.paynesville, grade_level=grade_6
        ).first()

        self.principal = _person("principal@gojo.lr", RoleMembership.Role.PRINCIPAL)
        self.support_sinkor = _person(
            "transport.sinkor@gojo.lr",
            RoleMembership.Role.SUPPORT_STAFF,
            campus=self.sinkor,
        )
        self.teacher = _person(
            "teacher@gojo.lr",
            RoleMembership.Role.TEACHER,
            campus=self.sinkor,
        )

        self.student_user = _person("student1@gojo.lr", RoleMembership.Role.STUDENT)
        self.student_1 = Student.objects.create(
            student_code="GI-2026-8001",
            full_name="Fatu Kamara",
            campus=self.sinkor,
            current_classroom=self.sinkor_class,
            date_of_birth=date(2013, 4, 12),
            gender=Student.Gender.FEMALE,
            user=self.student_user,
        )
        self.student_2 = Student.objects.create(
            student_code="GI-2026-8002",
            full_name="Joseph Kollie",
            campus=self.sinkor,
            current_classroom=self.sinkor_class,
            date_of_birth=date(2013, 8, 21),
            gender=Student.Gender.MALE,
        )
        self.student_pv = Student.objects.create(
            student_code="GI-2026-8003",
            full_name="Mary Toe",
            campus=self.paynesville,
            current_classroom=self.paynesville_class,
            date_of_birth=date(2013, 2, 5),
            gender=Student.Gender.FEMALE,
        )

        self.parent_user = _person("parent1@gojo.lr", RoleMembership.Role.PARENT)
        self.guardian = GuardianProfile.objects.create(
            full_name="Martha Kamara",
            phone="+231770998877",
            user=self.parent_user,
        )
        StudentGuardianLink.objects.create(
            student=self.student_1,
            guardian=self.guardian,
            relationship=StudentGuardianLink.Relationship.MOTHER,
            is_primary=True,
        )

    def _create_route(
        self,
        *,
        user=None,
        role=RoleMembership.Role.PRINCIPAL,
        campus=None,
        code="RTE-SK-01",
        name="Sinkor–Tubman Blvd Express",
        seat_capacity=2,
    ):
        user = user or self.principal
        campus = campus or self.sinkor
        return self.client.post(
            ROUTES_URL,
            {
                "campus_id": str(campus.pk),
                "code": code,
                "name": name,
                "vehicle_plate": "LBR-BUS-104",
                "seat_capacity": seat_capacity,
                "driver_name": "Moses Kollie",
                "driver_phone": "0770412301",
                "conductor_name": "Comfort Toe",
                "conductor_phone": "+231886412302",
                "stops": [
                    {
                        "order": 1,
                        "stop_name": "ELWA Junction",
                        "pickup_time": "06:45",
                        "dropoff_time": "15:45",
                    },
                    {
                        "order": 2,
                        "stop_name": "Sinkor 12th Street",
                        "pickup_time": "07:10",
                        "dropoff_time": "15:20",
                    },
                ],
            },
            content_type="application/json",
            **_auth(user, role),
        )

    def test_route_crud_phone_normalization_and_inline_stop_reorder(self):
        res = self._create_route(
            user=self.support_sinkor,
            role=RoleMembership.Role.SUPPORT_STAFF,
        )
        self.assertEqual(res.status_code, 201, res.content)
        data = res.json()
        self.assertEqual(data["code"], "RTE-SK-01")
        self.assertEqual(data["driver_phone"], "+231770412301")
        self.assertEqual(data["conductor_phone"], "+231886412302")
        self.assertEqual(len(data["stops"]), 2)
        self.assertEqual(data["stops"][0]["stop_name"], "ELWA Junction")

        # Duplicate code on same campus rejected.
        dup = self._create_route()
        self.assertEqual(dup.status_code, 400)

        # Invalid phone rejected.
        bad_phone = self.client.post(
            ROUTES_URL,
            {
                "campus_id": str(self.sinkor.pk),
                "code": "RTE-SK-99",
                "name": "Bad Phone Route",
                "vehicle_plate": "LBR-99",
                "seat_capacity": 10,
                "driver_name": "Driver",
                "driver_phone": "12345",
                "stops": [{"order": 1, "stop_name": "Stop 1"}],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(bad_phone.status_code, 400)
        self.assertIn("driver_phone", bad_phone.json()["fields"])

        # Support staff cannot create route on another campus.
        cross = self._create_route(
            user=self.support_sinkor,
            role=RoleMembership.Role.SUPPORT_STAFF,
            campus=self.paynesville,
            code="RTE-PV-01",
        )
        self.assertEqual(cross.status_code, 403)

        # Reorder stops inline and add a 3rd stop without unique-order collision.
        stop1, stop2 = data["stops"]
        patch = self.client.patch(
            f"{ROUTES_URL}{data['id']}/",
            {
                "stops": [
                    {
                        "id": stop2["id"],
                        "order": 1,
                        "stop_name": "Sinkor 12th Street",
                        "pickup_time": "06:50",
                        "dropoff_time": "15:35",
                    },
                    {
                        "id": stop1["id"],
                        "order": 2,
                        "stop_name": "ELWA Junction",
                        "pickup_time": "07:05",
                        "dropoff_time": "15:20",
                    },
                    {
                        "order": 3,
                        "stop_name": "Gojo Sinkor Campus",
                        "pickup_time": "07:25",
                        "dropoff_time": "15:00",
                    },
                ]
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(patch.status_code, 200, patch.content)
        stops_after = patch.json()["stops"]
        self.assertEqual(
            [s["stop_name"] for s in stops_after],
            ["Sinkor 12th Street", "ELWA Junction", "Gojo Sinkor Campus"],
        )

    def test_assignment_capacity_guardrail_and_principal_override(self):
        route_res = self._create_route(seat_capacity=1)
        self.assertEqual(route_res.status_code, 201)
        route = route_res.json()
        stop_1 = route["stops"][0]
        stop_2 = route["stops"][1]

        # 1st student fits capacity (1/1).
        r1 = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_1.pk),
                "route_id": route["id"],
                "stop_id": stop_1["id"],
            },
            content_type="application/json",
            **_auth(self.support_sinkor, RoleMembership.Role.SUPPORT_STAFF),
        )
        self.assertEqual(r1.status_code, 201, r1.content)

        # Duplicate assignment for same student in same academic year returns 409 conflict.
        dup = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_1.pk),
                "route_id": route["id"],
                "stop_id": stop_2["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(dup.json()["code"], "student_already_assigned")

        # Updating stop on the same route succeeds without capacity error.
        same_route_patch = self.client.patch(
            f"{ASSIGNMENTS_URL}{r1.json()['id']}/",
            {"stop_id": stop_2["id"]},
            content_type="application/json",
            **_auth(self.support_sinkor, RoleMembership.Role.SUPPORT_STAFF),
        )
        self.assertEqual(same_route_patch.status_code, 200, same_route_patch.content)
        self.assertEqual(same_route_patch.json()["stop_id"], stop_2["id"])

        # 2nd student exceeds seat_capacity=1 -> 409 capacity warning.
        r2_warn = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_2.pk),
                "route_id": route["id"],
                "stop_id": stop_1["id"],
            },
            content_type="application/json",
            **_auth(self.support_sinkor, RoleMembership.Role.SUPPORT_STAFF),
        )
        self.assertEqual(r2_warn.status_code, 409)
        self.assertEqual(r2_warn.json()["code"], "route_capacity_exceeded")

        # Support staff cannot confirm over-capacity -> 403.
        r2_support_override = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_2.pk),
                "route_id": route["id"],
                "stop_id": stop_1["id"],
                "confirm_over_capacity": True,
            },
            content_type="application/json",
            **_auth(self.support_sinkor, RoleMembership.Role.SUPPORT_STAFF),
        )
        self.assertEqual(r2_support_override.status_code, 403)
        self.assertEqual(r2_support_override.json()["code"], "principal_override_required")

        # Principal confirms over-capacity -> 201 and audit event recorded.
        r2_ok = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_2.pk),
                "route_id": route["id"],
                "stop_id": stop_1["id"],
                "confirm_over_capacity": True,
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(r2_ok.status_code, 201, r2_ok.content)
        self.assertTrue(r2_ok.json()["over_capacity_approved"])
        self.assertTrue(
            AuditEvent.objects.filter(
                module="transport",
                action="assigned_over_capacity",
                entity_id=r2_ok.json()["id"],
            ).exists()
        )

        # Cannot remove a stop that has assigned students.
        remove_stop = self.client.patch(
            f"{ROUTES_URL}{route['id']}/",
            {
                "stops": [
                    {
                        "id": stop_2["id"],
                        "order": 1,
                        "stop_name": "Sinkor 12th Street",
                    }
                ]
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(remove_stop.status_code, 400)

        # Cannot delete route while assignments exist.
        del_route = self.client.delete(
            f"{ROUTES_URL}{route['id']}/",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(del_route.status_code, 400)

        # Deactivating route is allowed with existing riders, but blocks new assignments.
        deact = self.client.patch(
            f"{ROUTES_URL}{route['id']}/",
            {"is_active": False},
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(deact.status_code, 200)
        self.assertFalse(deact.json()["is_active"])

        self.client.delete(
            f"{ASSIGNMENTS_URL}{r2_ok.json()['id']}/",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        assign_inactive = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_2.pk),
                "route_id": route["id"],
                "stop_id": stop_1["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(assign_inactive.status_code, 400)

    def test_cross_campus_past_year_and_withdrawal_release(self):
        route_sk = self._create_route(code="RTE-SK-01", seat_capacity=5).json()
        route_pv = self._create_route(
            campus=self.paynesville,
            code="RTE-PV-01",
            name="Paynesville Shuttle",
            seat_capacity=5,
        ).json()

        # Cross-campus student rejected.
        cross = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_pv.pk),
                "route_id": route_sk["id"],
                "stop_id": route_sk["stops"][0]["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(cross.status_code, 400)

        # Past academic year is read-only.
        past_res = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_1.pk),
                "route_id": route_sk["id"],
                "stop_id": route_sk["stops"][0]["id"],
                "academic_year_id": str(self.past_year.pk),
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(past_res.status_code, 400)

        # Assign student_1 in current year and also seed a historical assignment in past_year.
        StudentBusAssignment.objects.create(
            student=self.student_1,
            route_id=route_sk["id"],
            stop_id=route_sk["stops"][0]["id"],
            academic_year=self.past_year,
        )
        curr = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_1.pk),
                "route_id": route_sk["id"],
                "stop_id": route_sk["stops"][0]["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(curr.status_code, 201)

        # Student detail endpoint exposes bus_assignment.
        stu_detail = self.client.get(
            f"/api/demo/v1/students/{self.student_1.pk}/",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(stu_detail.status_code, 200)
        self.assertEqual(
            stu_detail.json()["bus_assignment"]["route_code"],
            "RTE-SK-01",
        )

        # Reassign student_2 from Sinkor? Test campus transfer on student_1 releases current-year assignment.
        transfer = self.client.patch(
            f"/api/demo/v1/students/{self.student_1.pk}/",
            {"campus_id": str(self.paynesville.pk), "classroom_id": None},
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(transfer.status_code, 200, transfer.content)
        self.assertIsNone(transfer.json()["bus_assignment"])
        self.assertFalse(
            StudentBusAssignment.objects.filter(
                student=self.student_1, academic_year=self.year
            ).exists()
        )
        # Historical past-year assignment remains intact.
        self.assertTrue(
            StudentBusAssignment.objects.filter(
                student=self.student_1, academic_year=self.past_year
            ).exists()
        )

        # Assign student_2 then withdraw -> current-year assignment released.
        a2 = self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_2.pk),
                "route_id": route_sk["id"],
                "stop_id": route_sk["stops"][0]["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(a2.status_code, 201)
        withdraw = self.client.post(
            f"/api/demo/v1/students/{self.student_2.pk}/withdraw/",
            {},
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.assertEqual(withdraw.status_code, 200)
        self.assertFalse(
            StudentBusAssignment.objects.filter(
                student=self.student_2, academic_year=self.year
            ).exists()
        )

        # Verify Paynesville route exists and is isolated.
        self.assertEqual(route_pv["campus_id"], str(self.paynesville.pk))

    def test_portal_privacy_and_role_visibility(self):
        route_sk = self._create_route(code="RTE-SK-01", seat_capacity=5).json()
        self._create_route(
            campus=self.paynesville,
            code="RTE-PV-01",
            name="Paynesville Shuttle",
            seat_capacity=5,
        )
        # Assign both Sinkor students to the same route.
        self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_1.pk),
                "route_id": route_sk["id"],
                "stop_id": route_sk["stops"][0]["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )
        self.client.post(
            ASSIGNMENTS_URL,
            {
                "student_id": str(self.student_2.pk),
                "route_id": route_sk["id"],
                "stop_id": route_sk["stops"][1]["id"],
            },
            content_type="application/json",
            **_auth(self.principal, RoleMembership.Role.PRINCIPAL),
        )

        # Student sees only Sinkor routes (no Paynesville) and only their own assignment.
        stu_routes = self.client.get(
            ROUTES_URL,
            **_auth(self.student_user, RoleMembership.Role.STUDENT),
        )
        self.assertEqual(stu_routes.status_code, 200)
        self.assertEqual(len(stu_routes.json()["results"]), 1)
        self.assertNotIn("assigned_count", stu_routes.json()["results"][0])

        stu_detail = self.client.get(
            f"{ROUTES_URL}{route_sk['id']}/",
            **_auth(self.student_user, RoleMembership.Role.STUDENT),
        )
        self.assertEqual(stu_detail.status_code, 200)
        self.assertEqual(len(stu_detail.json()["assignments"]), 1)
        self.assertEqual(
            stu_detail.json()["assignments"][0]["student_id"],
            str(self.student_1.pk),
        )

        # Parent sees only linked child's assignment, never other students.
        par_assigns = self.client.get(
            ASSIGNMENTS_URL,
            **_auth(self.parent_user, RoleMembership.Role.PARENT),
        )
        self.assertEqual(par_assigns.status_code, 200)
        self.assertEqual(len(par_assigns.json()["results"]), 1)
        self.assertEqual(
            par_assigns.json()["results"][0]["student_id"],
            str(self.student_1.pk),
        )

        # Teacher can read routes but cannot create/assign.
        tea_post = self.client.post(
            ROUTES_URL,
            {},
            content_type="application/json",
            **_auth(self.teacher, RoleMembership.Role.TEACHER),
        )
        self.assertEqual(tea_post.status_code, 403)
