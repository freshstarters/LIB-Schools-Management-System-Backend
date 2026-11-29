"""Business Manager rename, vice principals, departments, and sessions."""

import uuid

from django.test import TestCase, override_settings

from core.helpers.permissions import allows
from core.models import RoleMembership, User
from core.tests.support import bearer_for
from demo.models import Campus, Classroom, Department, GradeLevel
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

TIMETABLE = "/api/demo/v1/timetable/"
CLASSES = "/api/demo/v1/classes/"
TEACHERS = "/api/demo/v1/teachers/"
DEPARTMENTS = "/api/demo/v1/departments/"
SETTINGS = "/api/demo/v1/settings/"
ATTENDANCE = "/api/demo/v1/attendance/"
PASSWORD = "test-pass-123"


def _person(email, role, campus=None):
    user = User.objects.create_user(
        email,
        PASSWORD,
        app_scope=User.AppScope.DEMO,
        display_name=email.split("@")[0],
    )
    RoleMembership.objects.create(user=user, role=role, campus_id=campus)
    return user


def _auth(user, role):
    return {"HTTP_AUTHORIZATION": bearer_for(user, role)}


@override_settings(
    DEBUG=True,
    STORAGES={
        "default": {
            "BACKEND": "django.core.files.storage.memory.InMemoryStorage",
            "OPTIONS": {"location": "test-media", "base_url": "/media/"},
        },
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class RolesSessionsTests(TestCase):
    def setUp(self):
        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()
        self.principal = _person("principal.roles@gojo.test", "principal")
        self.instruction = _person(
            "instruction.roles@gojo.test",
            "vice_principal_instruction",
        )
        self.student_affairs = _person(
            "affairs.roles@gojo.test",
            "vice_principal_student_affairs",
        )
        self.administration = _person(
            "admin.roles@gojo.test",
            "vice_principal_administration",
        )
        self.registrar = _person("registrar.roles@gojo.test", "registrar")
        self.business = _person("business.roles@gojo.test", "business_manager")
        self.teacher = _person("teacher.roles@gojo.test", "teacher")
        self.math = __import__("demo.models", fromlist=["Subject"]).Subject.objects.get(
            code="mathematics"
        )
        self.paynesville = Campus.objects.get(code="paynesville")
        self.classroom = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 6",
            section_name="A",
        )

    def test_business_manager_keeps_finance_settings_write(self):
        response = self.client.patch(
            SETTINGS,
            data={"lrd_per_usd": "200.00"},
            content_type="application/json",
            **_auth(self.business, "business_manager"),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["lrd_per_usd"], "200.00")

    def test_instruction_can_write_timetable_and_cannot_void_fees(self):
        self.assertFalse(allows("vice_principal_instruction", "fees", "delete"))
        ClassSubjectAssignment = __import__(
            "demo.models", fromlist=["ClassSubjectAssignment"]
        ).ClassSubjectAssignment
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom,
            subject=self.math,
            defaults={"teacher": self.teacher},
        )
        created = self.client.post(
            TIMETABLE,
            data={
                "classroom_id": str(self.classroom.pk),
                "day_of_week": "monday",
                "period_number": 1,
                "subject_id": str(self.math.pk),
                "teacher_id": str(self.teacher.pk),
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.instruction, "vice_principal_instruction"),
        )
        self.assertEqual(created.status_code, 201, created.content)
        denied = self.client.post(
            TIMETABLE,
            data={
                "classroom_id": str(self.classroom.pk),
                "day_of_week": "tuesday",
                "period_number": 1,
                "subject_id": str(self.math.pk),
                "teacher_id": str(self.teacher.pk),
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(denied.status_code, 403)

    def test_administration_can_edit_staff_not_create(self):
        from demo.models import StaffProfile

        profile = StaffProfile.objects.create(
            staff_code="STF-2026-9001",
            full_name="Editable Staff",
            role=StaffProfile.Role.TEACHER,
            phone="+231770009001",
            email="editable.staff@gojo.test",
            employment_status=StaffProfile.EmploymentStatus.ACTIVE,
        )
        patched = self.client.patch(
            f"{TEACHERS}{profile.pk}/",
            data={"job_title": "Homeroom Lead"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.administration, "vice_principal_administration"),
        )
        self.assertEqual(patched.status_code, 200, patched.content)
        self.assertEqual(patched.json()["job_title"], "Homeroom Lead")
        created = self.client.post(
            TEACHERS,
            data={
                "full_name": "New Staff",
                "role": "teacher",
                "phone": "+231770009002",
                "email": "new.staff.roles@gojo.test",
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.administration, "vice_principal_administration"),
        )
        self.assertEqual(created.status_code, 403)

    def test_grade_nine_has_no_department_and_evening_science(self):
        grade_nine = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 9",
            section_name="A",
        )
        self.assertIsNone(grade_nine.department_id)
        grade_eleven = Classroom.objects.get(
            campus=self.paynesville,
            grade_level__name="Grade 11",
            department__name="General Science",
            section_name="",
        )
        self.assertEqual(grade_eleven.session, Classroom.Session.EVENING)
        self.assertEqual(grade_eleven.department.name, "General Science")
        self.assertEqual(grade_eleven.display_name, "Grade 11 · General Science")
        listed = self.client.get(CLASSES, **_auth(self.principal, "principal"))
        self.assertEqual(listed.status_code, 200)
        evening = next(row for row in listed.json() if row["id"] == str(grade_eleven.pk))
        self.assertEqual(evening["period_times"][0]["starts_at"], "17:00")

    def test_nursery_rejects_evening_and_period_seven(self):
        nursery = GradeLevel.objects.get(name="Nursery")
        campus = Campus.objects.get(code="gardnersville")
        science = Department.objects.get(name="General Science")
        denied = self.client.post(
            CLASSES,
            data={
                "campus_id": str(campus.pk),
                "academic_year_id": str(self.classroom.academic_year_id),
                "grade_level_id": str(nursery.pk),
                "section_name": "Z",
                "session": "evening",
                "capacity": 20,
                "room_label": "N-Z",
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(denied.status_code, 400)
        self.assertIn("session", denied.json()["fields"])
        ClassSubjectAssignment = __import__(
            "demo.models", fromlist=["ClassSubjectAssignment"]
        ).ClassSubjectAssignment
        ClassSubjectAssignment.objects.update_or_create(
            classroom=self.classroom,
            subject=self.math,
            defaults={"teacher": self.teacher},
        )
        period = self.client.post(
            TIMETABLE,
            data={
                "classroom_id": str(self.classroom.pk),
                "day_of_week": "wednesday",
                "period_number": 7,
                "subject_id": str(self.math.pk),
                "teacher_id": str(self.teacher.pk),
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(period.status_code, 400)
        self.assertIn("period_number", period.json()["fields"])
        _ = science

    def test_administration_can_rename_department_not_create(self):
        row = Department.objects.get(name="Visual Arts")
        renamed = self.client.patch(
            f"{DEPARTMENTS}{row.pk}/",
            data={"name": "Visual & Performing Arts"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.administration, "vice_principal_administration"),
        )
        self.assertEqual(renamed.status_code, 200, renamed.content)
        created = self.client.post(
            DEPARTMENTS,
            data={"name": "Music"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.administration, "vice_principal_administration"),
        )
        self.assertEqual(created.status_code, 403)

    def test_student_affairs_can_write_attendance_registrar_cannot(self):
        from demo.models import Student

        student = Student.objects.create(
            student_code="GI-2026-9001",
            full_name="Roll Call",
            campus=self.paynesville,
            current_classroom=self.classroom,
            date_of_birth="2014-01-01",
            gender=Student.Gender.FEMALE,
            status=Student.Status.ACTIVE,
        )
        allowed = self.client.post(
            f"{ATTENDANCE}bulk/",
            data={
                "classroom_id": str(self.classroom.pk),
                "date": "2026-11-28",
                "records": [{"student_id": str(student.pk), "status": "Present"}],
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.student_affairs, "vice_principal_student_affairs"),
        )
        self.assertEqual(allowed.status_code, 200, allowed.content)
        denied = self.client.post(
            f"{ATTENDANCE}bulk/",
            data={
                "classroom_id": str(self.classroom.pk),
                "date": "2026-11-28",
                "records": [{"student_id": str(student.pk), "status": "Absent"}],
            },
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **_auth(self.registrar, "registrar"),
        )
        self.assertEqual(denied.status_code, 403)
