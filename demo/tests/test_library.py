"""Library & Textbooks catalog, circulation, overdue tracking, and PDF material tests."""

from datetime import date, timedelta
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import AuditEvent, RoleMembership, User
from core.tests.support import bearer_for
from demo.models import (
    Campus,
    ClassSubjectAssignment,
    Classroom,
    Department,
    GradeLevel,
    GuardianProfile,
    LibraryBook,
    SchoolConfig,
    StaffProfile,
    Student,
    StudentGuardianLink,
    Subject,
)
from demo.service.class_service import ensure_classrooms, ensure_subjects
from demo.service.school_service import ensure_school_profile

BOOKS_URL = "/api/demo/v1/library/books/"
LOANS_URL = "/api/demo/v1/library/loans/"
MATERIALS_URL = "/api/demo/v1/library/materials/"

VALID_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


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


class LibraryTests(TestCase):
    def setUp(self):
        self.media_dir = tempfile.mkdtemp(prefix="gojo_lib_test_")
        self.media_override = override_settings(
            STORAGE_BACKEND="local",
            DEBUG=True,
            MEDIA_ROOT=self.media_dir,
            STORAGES={
                "default": {
                    "BACKEND": "django.core.files.storage.FileSystemStorage",
                    "OPTIONS": {"location": self.media_dir, "base_url": "/media/"},
                },
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
                },
            },
            CELERY_BROKER_URL="",
            REDIS_URL="",
        )
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)

        ensure_school_profile()
        ensure_subjects()
        ensure_classrooms()

        self.config = SchoolConfig.objects.select_related("academic_year").get()
        self.year = self.config.academic_year
        self.paynesville = Campus.objects.get(code="paynesville")
        self.sinkor = Campus.objects.get(code="sinkor")

        self.grade_6 = GradeLevel.objects.get(name="Grade 6")
        self.grade_10 = GradeLevel.objects.get(name="Grade 10")
        self.dept_science = Department.objects.get(name="General Science")
        self.dept_arts = Department.objects.get(name="General Arts")

        self.math = Subject.objects.get(code="mathematics")
        self.physics = Subject.objects.get(code="physics")
        self.english = Subject.objects.get(code="english-language")

        self.principal = _person("principal.lib@gojo.test", "principal")
        self.librarian = _person("librarian.lib@gojo.test", "support_staff")
        self.payne_librarian = _person(
            "payne.librarian@gojo.test", "support_staff", campus=self.paynesville
        )
        self.teacher = _person("teacher.lib@gojo.test", "teacher", campus=self.paynesville)
        self.bursar = _person("bursar.lib@gojo.test", "business_manager")

        self.librarian_staff = StaffProfile.objects.create(
            user=self.librarian,
            staff_code="STF-2026-9001",
            full_name="Martha Williams",
            role=StaffProfile.Role.SUPPORT_STAFF,
            job_title="Librarian",
            campus=self.paynesville,
        )
        self.teacher_staff = StaffProfile.objects.create(
            user=self.teacher,
            staff_code="STF-2026-9002",
            full_name="Grace Johnson",
            role=StaffProfile.Role.TEACHER,
            job_title="Physics Teacher",
            campus=self.paynesville,
        )

        self.g10_sci_class, _ = Classroom.objects.get_or_create(
            campus=self.paynesville,
            academic_year=self.year,
            grade_level=self.grade_10,
            section_name="A",
            department=self.dept_science,
            defaults={"session": Classroom.Session.MORNING},
        )
        self.g10_arts_class, _ = Classroom.objects.get_or_create(
            campus=self.paynesville,
            academic_year=self.year,
            grade_level=self.grade_10,
            section_name="B",
            department=self.dept_arts,
            defaults={"session": Classroom.Session.MORNING},
        )
        self.g6_class, _ = Classroom.objects.get_or_create(
            campus=self.paynesville,
            academic_year=self.year,
            grade_level=self.grade_6,
            section_name="A",
            department=None,
            defaults={"session": Classroom.Session.MORNING},
        )
        self.sinkor_g6_class, _ = Classroom.objects.get_or_create(
            campus=self.sinkor,
            academic_year=self.year,
            grade_level=self.grade_6,
            section_name="A",
            department=None,
            defaults={"session": Classroom.Session.MORNING},
        )

        ClassSubjectAssignment.objects.get_or_create(
            classroom=self.g10_sci_class,
            subject=self.physics,
            defaults={"teacher": self.teacher},
        )

        self.student_g10_sci_user = _person(
            "satta.lib@gojo.test", "student", campus=self.paynesville
        )
        self.student_g10_sci = Student.objects.create(
            student_code="GI-2026-9101",
            user=self.student_g10_sci_user,
            full_name="Satta Kamara",
            campus=self.paynesville,
            current_classroom=self.g10_sci_class,
            date_of_birth=date(2009, 5, 10),
            gender=Student.Gender.FEMALE,
        )

        self.student_g10_arts_user = _person(
            "flomo.lib@gojo.test", "student", campus=self.paynesville
        )
        self.student_g10_arts = Student.objects.create(
            student_code="GI-2026-9102",
            user=self.student_g10_arts_user,
            full_name="Flomo Morris",
            campus=self.paynesville,
            current_classroom=self.g10_arts_class,
            date_of_birth=date(2009, 8, 22),
            gender=Student.Gender.MALE,
        )

        self.student_g6_user = _person(
            "blessing.lib@gojo.test", "student", campus=self.paynesville
        )
        self.student_g6 = Student.objects.create(
            student_code="GI-2026-9103",
            user=self.student_g6_user,
            full_name="Blessing Kollie",
            campus=self.paynesville,
            current_classroom=self.g6_class,
            date_of_birth=date(2014, 3, 14),
            gender=Student.Gender.FEMALE,
        )

        self.sinkor_student = Student.objects.create(
            student_code="GI-2026-9104",
            full_name="Prince Tarnue",
            campus=self.sinkor,
            current_classroom=self.sinkor_g6_class,
            date_of_birth=date(2014, 1, 9),
            gender=Student.Gender.MALE,
        )

        self.parent_user = _person("parent.lib@gojo.test", "parent")
        self.parent_profile = GuardianProfile.objects.create(
            user=self.parent_user,
            full_name="Korto Flomo",
        )
        StudentGuardianLink.objects.create(
            student=self.student_g10_sci,
            guardian=self.parent_profile,
            relationship=StudentGuardianLink.Relationship.MOTHER,
            is_primary=True,
        )

    def test_catalog_crud_and_permissions(self):
        # Teacher cannot create books
        res = self.client.post(
            BOOKS_URL,
            data={
                "campus_id": str(self.paynesville.pk),
                "code": "PHY-101",
                "title": "Senior Physics",
                "total_copies": 5,
            },
            content_type="application/json",
            **_auth(self.teacher, "teacher"),
        )
        self.assertEqual(res.status_code, 403)

        # Librarian creates a book
        create_res = self.client.post(
            BOOKS_URL,
            data={
                "campus_id": str(self.paynesville.pk),
                "code": "PHY-101",
                "title": "Senior Physics",
                "author": "WAEC Press",
                "subject": "Physics",
                "grade_level_id": str(self.grade_10.pk),
                "total_copies": 3,
                "shelf_location": "S-12",
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(create_res.status_code, 201, create_res.content)
        created = create_res.json()
        book_id = created["id"]
        self.assertEqual(created["available_copies"], 3)

        # Duplicate code on same campus fails
        dup_res = self.client.post(
            BOOKS_URL,
            data={
                "campus_id": str(self.paynesville.pk),
                "code": "PHY-101",
                "title": "Duplicate",
                "total_copies": 2,
            },
            content_type="application/json",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(dup_res.status_code, 400)

        # Update total_copies adjusts available_copies cleanly
        patch_res = self.client.patch(
            f"{BOOKS_URL}{book_id}/",
            data={"total_copies": 5, "shelf_location": "S-14"},
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.content)
        patched = patch_res.json()
        self.assertEqual(patched["total_copies"], 5)
        self.assertEqual(patched["available_copies"], 5)
        self.assertEqual(patched["shelf_location"], "S-14")

        # Delete book succeeds while no loans exist
        del_res = self.client.delete(
            f"{BOOKS_URL}{book_id}/",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(del_res.status_code, 204)

    def test_atomic_issue_last_copy_and_return(self):
        book = LibraryBook.objects.create(
            campus=self.paynesville,
            code="CHEM-01",
            title="General Chemistry",
            total_copies=1,
            available_copies=1,
        )
        due = (timezone.localdate() + timedelta(days=7)).isoformat()

        # Issue last available copy
        res1 = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book.pk),
                "borrower_type": "student",
                "borrower_id": str(self.student_g10_sci.pk),
                "due_date": due,
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(res1.status_code, 201, res1.content)
        body1 = res1.json()
        self.assertEqual(body1["status"], "ISSUED")
        book.refresh_from_db()
        self.assertEqual(book.available_copies, 0)

        # Subsequent issue fails cleanly with 400
        res2 = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book.pk),
                "borrower_type": "student",
                "borrower_id": str(self.student_g10_arts.pk),
                "due_date": due,
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(res2.status_code, 400)
        self.assertEqual(res2.json()["code"], "no_copies_available")
        book.refresh_from_db()
        self.assertEqual(book.available_copies, 0)

        # Cannot delete a book with loan history
        del_res = self.client.delete(
            f"{BOOKS_URL}{book.pk}/",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(del_res.status_code, 400)

        # Return copy increments available_copies and sets RETURNED
        loan_id = body1["id"]
        ret_res = self.client.post(
            f"{LOANS_URL}{loan_id}/return/",
            data={},
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(ret_res.status_code, 200, ret_res.content)
        ret_body = ret_res.json()
        self.assertEqual(ret_body["status"], "RETURNED")
        self.assertIsNotNone(ret_body["returned_at"])
        book.refresh_from_db()
        self.assertEqual(book.available_copies, 1)

        # Returning again fails cleanly
        ret2 = self.client.post(
            f"{LOANS_URL}{loan_id}/return/",
            data={},
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(ret2.status_code, 400)
        self.assertEqual(ret2.json()["code"], "already_returned")

    def test_circulation_guardrails_and_staff_loans(self):
        book_a = LibraryBook.objects.create(
            campus=self.paynesville,
            code="BIO-01",
            title="Senior Biology",
            total_copies=3,
            available_copies=3,
        )
        book_b = LibraryBook.objects.create(
            campus=self.paynesville,
            code="ENG-02",
            title="Composition Guide",
            total_copies=3,
            available_copies=3,
        )

        # Cross-campus student fails
        cross = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book_a.pk),
                "borrower_type": "student",
                "borrower_id": str(self.sinkor_student.pk),
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(cross.status_code, 400)
        self.assertEqual(cross.json()["code"], "campus_mismatch")

        # Issue book_a with past due date -> immediately flagged OVERDUE
        past_due = (timezone.localdate() - timedelta(days=3)).isoformat()
        overdue_issue = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book_a.pk),
                "borrower_type": "student",
                "borrower_id": str(self.student_g10_sci.pk),
                "due_date": past_due,
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(overdue_issue.status_code, 201, overdue_issue.content)
        self.assertEqual(overdue_issue.json()["status"], "OVERDUE")

        # Duplicate active loan of book_a blocked
        dup = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book_a.pk),
                "borrower_type": "student",
                "borrower_id": str(self.student_g10_sci.pk),
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(dup.status_code, 400)
        self.assertEqual(dup.json()["code"], "duplicate_active_loan")

        # Issuing book_b to the same student succeeds with overdue warning metadata
        second = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book_b.pk),
                "borrower_type": "student",
                "borrower_id": str(self.student_g10_sci.pk),
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(second.status_code, 201, second.content)
        self.assertEqual(second.json()["borrower_other_overdue_count"], 1)

        # Staff borrower issuance works
        staff_loan = self.client.post(
            LOANS_URL,
            data={
                "book_id": str(book_b.pk),
                "borrower_type": "staff",
                "borrower_id": str(self.teacher_staff.pk),
            },
            content_type="application/json",
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(staff_loan.status_code, 201, staff_loan.content)
        self.assertEqual(staff_loan.json()["borrower_type"], "staff")

        # Student detail exposes active and overdue loan counts
        student_detail = self.client.get(
            f"/api/demo/v1/students/{self.student_g10_sci.pk}/",
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(student_detail.status_code, 200)
        detail = student_detail.json()
        self.assertEqual(detail["active_loans_count"], 2)
        self.assertEqual(detail["overdue_loans_count"], 1)

        # Student sees only own loans; overdue filter works
        student_loans = self.client.get(
            f"{LOANS_URL}?overdue=1",
            **_auth(self.student_g10_sci_user, "student"),
        )
        self.assertEqual(student_loans.status_code, 200)
        loans_body = student_loans.json()
        self.assertEqual(len(loans_body["results"]), 1)
        self.assertEqual(loans_body["results"][0]["book_code"], "BIO-01")

    def test_pdf_upload_and_student_grade_department_access(self):
        # Teacher uploads PDF for assigned (Physics, Grade 10, General Science) -> 201
        ok_upload = self.client.post(
            MATERIALS_URL,
            data={
                "title": "Mechanics Notes",
                "subject_id": str(self.physics.pk),
                "grade_level_id": str(self.grade_10.pk),
                "department_id": str(self.dept_science.pk),
                "pdf_file": SimpleUploadedFile(
                    "mechanics.pdf", VALID_PDF, content_type="application/pdf"
                ),
            },
            **_auth(self.teacher, "teacher"),
        )
        self.assertEqual(ok_upload.status_code, 201, ok_upload.content)
        sci_mat_id = ok_upload.json()["id"]

        # Teacher cannot upload for unassigned subject (Math) -> 403
        unassigned_subj = self.client.post(
            MATERIALS_URL,
            data={
                "title": "Calculus",
                "subject_id": str(self.math.pk),
                "grade_level_id": str(self.grade_10.pk),
                "department_id": str(self.dept_science.pk),
                "pdf_file": SimpleUploadedFile(
                    "calc.pdf", VALID_PDF, content_type="application/pdf"
                ),
            },
            **_auth(self.teacher, "teacher"),
        )
        self.assertEqual(unassigned_subj.status_code, 403)

        # Teacher cannot upload for unassigned department (General Arts) -> 403
        unassigned_dept = self.client.post(
            MATERIALS_URL,
            data={
                "title": "Physics for Arts",
                "subject_id": str(self.physics.pk),
                "grade_level_id": str(self.grade_10.pk),
                "department_id": str(self.dept_arts.pk),
                "pdf_file": SimpleUploadedFile(
                    "arts.pdf", VALID_PDF, content_type="application/pdf"
                ),
            },
            **_auth(self.teacher, "teacher"),
        )
        self.assertEqual(unassigned_dept.status_code, 403)

        # Librarian can upload core Grade 10 English (no department) and Principal Grade 6 Math
        core_upload = self.client.post(
            MATERIALS_URL,
            data={
                "title": "Grade 10 Core English",
                "subject_id": str(self.english.pk),
                "grade_level_id": str(self.grade_10.pk),
                "pdf_file": SimpleUploadedFile(
                    "eng10.pdf", VALID_PDF, content_type="application/pdf"
                ),
            },
            **_auth(self.librarian, "support_staff"),
        )
        self.assertEqual(core_upload.status_code, 201, core_upload.content)
        core_mat_id = core_upload.json()["id"]

        g6_upload = self.client.post(
            MATERIALS_URL,
            data={
                "title": "Grade 6 Math Pack",
                "subject_id": str(self.math.pk),
                "grade_level_id": str(self.grade_6.pk),
                "pdf_file": SimpleUploadedFile(
                    "g6math.pdf", VALID_PDF, content_type="application/pdf"
                ),
            },
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(g6_upload.status_code, 201, g6_upload.content)
        g6_mat_id = g6_upload.json()["id"]

        # Reject non-PDF file -> 400
        bad_file = self.client.post(
            MATERIALS_URL,
            data={
                "title": "Not a PDF",
                "subject_id": str(self.math.pk),
                "grade_level_id": str(self.grade_6.pk),
                "pdf_file": SimpleUploadedFile(
                    "notes.txt", b"hello", content_type="text/plain"
                ),
            },
            **_auth(self.principal, "principal"),
        )
        self.assertEqual(bad_file.status_code, 400)

        # Grade 10 Science student downloads Grade 10 Science PDF & Core Grade 10 PDF -> 200
        dl_sci = self.client.get(
            f"{MATERIALS_URL}{sci_mat_id}/file/?download=1",
            **_auth(self.student_g10_sci_user, "student"),
        )
        self.assertEqual(dl_sci.status_code, 200)
        self.assertEqual(dl_sci["Content-Type"], "application/pdf")
        self.assertIn("attachment", dl_sci["Content-Disposition"])

        dl_core = self.client.get(
            f"{MATERIALS_URL}{core_mat_id}/file/",
            **_auth(self.student_g10_arts_user, "student"),
        )
        self.assertEqual(dl_core.status_code, 200)
        self.assertIn("inline", dl_core["Content-Disposition"])

        # Grade 10 Arts student cannot download Grade 10 Science PDF -> 403
        dl_other_dept = self.client.get(
            f"{MATERIALS_URL}{sci_mat_id}/file/?download=1",
            **_auth(self.student_g10_arts_user, "student"),
        )
        self.assertEqual(dl_other_dept.status_code, 403)

        # Grade 6 student cannot download Grade 10 Science PDF -> 403
        dl_other_grade = self.client.get(
            f"{MATERIALS_URL}{sci_mat_id}/file/?download=1",
            **_auth(self.student_g6_user, "student"),
        )
        self.assertEqual(dl_other_grade.status_code, 403)

        # Grade 10 Science student cannot download Grade 6 PDF -> 403
        dl_lower_grade = self.client.get(
            f"{MATERIALS_URL}{g6_mat_id}/file/?download=1",
            **_auth(self.student_g10_sci_user, "student"),
        )
        self.assertEqual(dl_lower_grade.status_code, 403)

        # Parent of Grade 10 Science student sees Grade 10 Science & Core, not Grade 6
        parent_list = self.client.get(
            MATERIALS_URL,
            **_auth(self.parent_user, "parent"),
        )
        self.assertEqual(parent_list.status_code, 200)
        parent_ids = {row["id"] for row in parent_list.json()["results"]}
        self.assertEqual(parent_ids, {sci_mat_id, core_mat_id})

        parent_forbidden = self.client.get(
            f"{MATERIALS_URL}{g6_mat_id}/file/",
            **_auth(self.parent_user, "parent"),
        )
        self.assertEqual(parent_forbidden.status_code, 403)

        # Audit events logged
        self.assertTrue(
            AuditEvent.objects.filter(app_scope="demo", module="library").exists()
        )
