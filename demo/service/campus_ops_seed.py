"""Idempotent seed helpers for Admissions, Bus Routes, and Communications."""

from datetime import date, time, timedelta
from decimal import Decimal

from django.utils import timezone

from core.integrations.sms_adapter import sms_sender_id
from core.models import RoleMembership, User
from demo.models import (
    AdmissionApplicant,
    Announcement,
    BusRoute,
    BusStop,
    Campus,
    Division,
    GradeLevel,
    GuardianProfile,
    ParentInquiry,
    ParentInquiryReply,
    SmsWallet,
    SmsWalletTransaction,
    Student,
    StudentBusAssignment,
    StudentGuardianLink,
)
from demo.service.attendance_service import ROSTER_STATUSES


def _campus_serves_grade(campus, grade):
    if campus is None or grade is None:
        return False
    return campus.grades_served.filter(pk=grade.pk).exists()


def _valid_grade_for_campus(campus, preferred_grade, grades_by_name):
    if _campus_serves_grade(campus, preferred_grade):
        return preferred_grade
    served = campus.grades_served.order_by("sort_order").first()
    if served is not None:
        return served
    return preferred_grade or next(iter(grades_by_name.values()), None)


def seed_applicants():
    campuses_by_code = {row.code: row for row in Campus.objects.prefetch_related("grades_served")}
    fallback_campus = Campus.objects.order_by("name").first()
    if fallback_campus is None:
        return 0
    grades_by_name = {row.name: row for row in GradeLevel.objects.order_by("sort_order")}
    if not grades_by_name:
        return 0

    sinkor = campuses_by_code.get("sinkor") or fallback_campus
    paynesville = campuses_by_code.get("paynesville") or fallback_campus
    gardnersville = campuses_by_code.get("gardnersville") or fallback_campus

    enrolled_student = (
        Student.objects.filter(
            campus=sinkor,
            status__in=ROSTER_STATUSES,
            current_classroom__grade_level__name="Grade 1",
        )
        .order_by("student_code")
        .first()
        or Student.objects.filter(campus=sinkor, status__in=ROSTER_STATUSES)
        .order_by("student_code")
        .first()
    )

    specs = (
        {
            "full_name": "Musu Kollie",
            "campus": gardnersville,
            "grade_name": "K1",
            "dob": date(2021, 4, 12),
            "gender": AdmissionApplicant.Gender.FEMALE,
            "guardian_name": "Parent of Musu",
            "guardian_phone": "+231770000001",
            "stage": AdmissionApplicant.Stage.INQUIRY,
            "previous_school": "Community Early Learning",
            "score": None,
            "notes": "Guardian requested morning ECE placement details.",
            "converted_student": None,
        },
        {
            "full_name": "Joseph Paye",
            "campus": sinkor,
            "grade_name": "Grade 4",
            "dob": date(2016, 8, 19),
            "gender": AdmissionApplicant.Gender.MALE,
            "guardian_name": "Parent of Joseph",
            "guardian_phone": "+231770000002",
            "stage": AdmissionApplicant.Stage.APPLICATION,
            "previous_school": "Tubman Blvd Elementary",
            "score": None,
            "notes": "Transfer transcript submitted at Sinkor registry.",
            "converted_student": None,
        },
        {
            "full_name": "Faith Toe",
            "campus": paynesville,
            "grade_name": "Grade 7",
            "dob": date(2013, 2, 25),
            "gender": AdmissionApplicant.Gender.FEMALE,
            "guardian_name": "Parent of Faith",
            "guardian_phone": "+231770000003",
            "stage": AdmissionApplicant.Stage.PLACEMENT_TEST,
            "previous_school": "Red Light Junior High",
            "score": Decimal("78.5"),
            "notes": "Completed Mathematics and English placement exam.",
            "converted_student": None,
        },
        {
            "full_name": "Daniel Freeman",
            "campus": sinkor,
            "grade_name": "Grade 1",
            "dob": date(2019, 6, 10),
            "gender": AdmissionApplicant.Gender.MALE,
            "guardian_name": "Parent of Daniel",
            "guardian_phone": "+231770000004",
            "stage": AdmissionApplicant.Stage.ACCEPTED,
            "previous_school": "Monrovia Daycare",
            "score": Decimal("84.0"),
            "notes": "Cleared for Sinkor Grade 1 Morning enrollment.",
            "converted_student": None,
        },
        {
            "full_name": "Helena Johnson",
            "campus": paynesville,
            "grade_name": "Grade 11",
            "dob": date(2009, 11, 3),
            "gender": AdmissionApplicant.Gender.FEMALE,
            "guardian_name": "Parent of Helena",
            "guardian_phone": "+231770000005",
            "stage": AdmissionApplicant.Stage.ACCEPTED,
            "previous_school": "ELWA Academy",
            "score": Decimal("86.5"),
            "notes": "Accepted for Paynesville Grade 11 General Science (Evening).",
            "converted_student": None,
        },
        {
            "full_name": "Comfort Massaquoi",
            "campus": sinkor,
            "grade_name": "Grade 1",
            "dob": date(2019, 3, 14),
            "gender": AdmissionApplicant.Gender.FEMALE,
            "guardian_name": "Parent of Comfort",
            "guardian_phone": "+231770000006",
            "stage": AdmissionApplicant.Stage.ENROLLED,
            "previous_school": "Congo Town Prep",
            "score": Decimal("88.5"),
            "notes": "Enrolled and invoiced for current academic year.",
            "converted_student": enrolled_student,
        },
        {
            "full_name": "Gbessay Flomo",
            "campus": sinkor,
            "grade_name": "Grade 10",
            "dob": date(2010, 9, 21),
            "gender": AdmissionApplicant.Gender.FEMALE,
            "guardian_name": "Parent of Gbessay",
            "guardian_phone": "+231770000007",
            "stage": AdmissionApplicant.Stage.WAITLISTED,
            "previous_school": "St. Teresa Annex",
            "score": Decimal("74.0"),
            "notes": "Waitlisted pending Senior High seat availability.",
            "converted_student": None,
        },
        {
            "full_name": "Samuel Kollie",
            "campus": paynesville,
            "grade_name": "Grade 6",
            "dob": date(2014, 1, 17),
            "gender": AdmissionApplicant.Gender.MALE,
            "guardian_name": "Parent of Samuel",
            "guardian_phone": "+231770000008",
            "stage": AdmissionApplicant.Stage.DECLINED,
            "previous_school": "Duport Road School",
            "score": Decimal("48.0"),
            "notes": "Placement score below grade-level entry threshold.",
            "converted_student": None,
        },
    )

    created = 0
    for spec in specs:
        target_campus = spec["campus"]
        target_grade = _valid_grade_for_campus(
            target_campus,
            grades_by_name.get(spec["grade_name"]),
            grades_by_name,
        )
        if target_grade is None:
            continue
        existing = AdmissionApplicant.objects.filter(full_name=spec["full_name"]).first()
        if existing is None:
            AdmissionApplicant.objects.create(
                full_name=spec["full_name"],
                date_of_birth=spec["dob"],
                gender=spec["gender"],
                target_campus=target_campus,
                target_grade=target_grade,
                guardian_name=spec["guardian_name"],
                guardian_phone=spec["guardian_phone"],
                stage=spec["stage"],
                previous_school=spec["previous_school"],
                placement_test_score=spec["score"],
                notes=spec["notes"],
                converted_student=spec["converted_student"],
            )
            created += 1
            continue

        updates = []
        if not _campus_serves_grade(existing.target_campus, existing.target_grade):
            existing.target_campus = target_campus
            existing.target_grade = target_grade
            updates.extend(["target_campus", "target_grade"])
        if existing.placement_test_score is None and spec["score"] is not None:
            existing.placement_test_score = spec["score"]
            updates.append("placement_test_score")
        if (
            existing.stage == AdmissionApplicant.Stage.ENROLLED
            and existing.converted_student_id is None
            and spec["converted_student"] is not None
        ):
            existing.converted_student = spec["converted_student"]
            updates.append("converted_student")
        if updates:
            updates.append("updated_at")
            existing.save(update_fields=updates)

    return created


def seed_transport_routes(year):
    campuses_by_code = {row.code: row for row in Campus.objects.order_by("name")}
    if not campuses_by_code:
        return {"routes": 0, "assignments": 0}

    specs = []
    sinkor = campuses_by_code.get("sinkor")
    if sinkor is not None:
        specs.append(
            (
                sinkor,
                "RTE-SK-01",
                "Sinkor–Tubman Blvd Express",
                "LBR-BUS-104",
                32,
                "Moses Kollie",
                "+231770412301",
                "Comfort Toe",
                "+231886412302",
                [
                    ("ELWA Junction", time(6, 45), time(15, 45)),
                    ("Airfield Shortcut", time(7, 0), time(15, 30)),
                    ("Sinkor 12th Street", time(7, 15), time(15, 15)),
                    ("Gojo Sinkor Campus", time(7, 30), time(15, 0)),
                ],
            )
        )
    paynesville = campuses_by_code.get("paynesville")
    if paynesville is not None:
        specs.append(
            (
                paynesville,
                "RTE-PV-01",
                "Paynesville–Red Light Shuttle",
                "LBR-BUS-208",
                28,
                "Samuel Flomo",
                "+231770523401",
                "Grace Tarnue",
                "+231886523402",
                [
                    ("Red Light Market", time(6, 40), time(15, 50)),
                    ("Duport Road Junction", time(6, 55), time(15, 35)),
                    ("SKD Boulevard", time(7, 10), time(15, 20)),
                    ("Gojo Paynesville Campus", time(7, 25), time(15, 0)),
                ],
            )
        )
    gardnersville = campuses_by_code.get("gardnersville")
    if gardnersville is not None:
        specs.append(
            (
                gardnersville,
                "RTE-GV-01",
                "Gardnersville–Freeway Shuttle",
                "LBR-BUS-312",
                24,
                "Emmanuel Tokpah",
                "+231770634501",
                "Benduu Kollie",
                "+231886634502",
                [
                    ("Dualah Market Junction", time(6, 45), time(15, 45)),
                    ("Caldwell Junction", time(7, 0), time(15, 30)),
                    ("Barnersville Road", time(7, 15), time(15, 15)),
                    ("Gojo Gardnersville Campus", time(7, 30), time(15, 0)),
                ],
            )
        )

    covered_ids = {row[0].pk for row in specs}
    for campus in Campus.objects.order_by("name"):
        if campus.pk in covered_ids:
            continue
        short = (campus.code or "CMP")[:4].upper()
        specs.append(
            (
                campus,
                f"RTE-{short}-01",
                f"{campus.name} Shuttle",
                f"LBR-BUS-{short}",
                24,
                "David Cooper",
                "+231770700101",
                "Hawa Sheriff",
                "+231886700102",
                [
                    (f"{campus.catchment_zone or campus.name} Junction", time(6, 45), time(15, 45)),
                    ("Main Road Stop", time(7, 5), time(15, 25)),
                    (f"Gojo {campus.name}", time(7, 25), time(15, 0)),
                ],
            )
        )

    routes_created = 0
    assignments_created = 0
    routes_by_campus = {}
    for (
        campus,
        code,
        name,
        plate,
        capacity,
        driver_name,
        driver_phone,
        conductor_name,
        conductor_phone,
        stop_specs,
    ) in specs:
        route, made = BusRoute.objects.get_or_create(
            campus=campus,
            code=code,
            defaults={
                "name": name,
                "vehicle_plate": plate,
                "seat_capacity": capacity,
                "driver_name": driver_name,
                "driver_phone": driver_phone,
                "conductor_name": conductor_name,
                "conductor_phone": conductor_phone,
                "is_active": True,
            },
        )
        if made:
            routes_created += 1
        stops = []
        for idx, (stop_name, pickup_t, dropoff_t) in enumerate(stop_specs, start=1):
            stop, _ = BusStop.objects.get_or_create(
                route=route,
                order=idx,
                defaults={
                    "stop_name": stop_name,
                    "pickup_time": pickup_t,
                    "dropoff_time": dropoff_t,
                },
            )
            stops.append(stop)
        routes_by_campus[campus.pk] = (route, stops)

    priority_ids = set(
        StudentGuardianLink.objects.filter(guardian__user__isnull=False).values_list(
            "student_id", flat=True
        )
    )
    priority_ids.update(
        Student.objects.filter(user__isnull=False).values_list("id", flat=True)
    )

    for campus_id, (route, stops) in routes_by_campus.items():
        boarding_stops = stops[:-1] or stops
        campus_students = list(
            Student.objects.filter(campus_id=campus_id, status__in=ROSTER_STATUSES).order_by(
                "student_code"
            )
        )
        ordered = sorted(
            campus_students,
            key=lambda s: (0 if s.pk in priority_ids else 1, s.student_code),
        )[:4]
        for idx, student in enumerate(ordered):
            if StudentBusAssignment.objects.filter(
                student=student, academic_year=year
            ).exists():
                continue
            stop = boarding_stops[idx % len(boarding_stops)]
            StudentBusAssignment.objects.create(
                student=student,
                route=route,
                stop=stop,
                academic_year=year,
            )
            assignments_created += 1

    return {"routes": routes_created, "assignments": assignments_created}


def seed_communications():
    principal = User.objects.filter(
        memberships__role=RoleMembership.Role.PRINCIPAL,
        app_scope=User.AppScope.DEMO,
    ).first()
    bursar = User.objects.filter(
        memberships__role=RoleMembership.Role.BUSINESS_MANAGER,
        app_scope=User.AppScope.DEMO,
    ).first()

    wallet, wallet_created = SmsWallet.objects.get_or_create(
        singleton=True,
        defaults={
            "balance_lrd": Decimal("28450.00"),
            "unit_cost_lrd": Decimal("15.00"),
            "sender_id": sms_sender_id(),
        },
    )
    if wallet_created or not SmsWalletTransaction.objects.filter(wallet=wallet).exists():
        SmsWalletTransaction.objects.create(
            wallet=wallet,
            transaction_type=SmsWalletTransaction.TransactionType.TOPUP,
            amount_lrd=Decimal("28450.00"),
            balance_after_lrd=wallet.balance_lrd,
            payment_method=SmsWalletTransaction.PaymentMethod.LONESTAR_MTN_MOMO,
            reference="MOMO-SEED-28450",
            note="Opening Gojo Institute Parent SMS Wallet balance",
            created_by=bursar or principal,
        )
    elif (
        wallet.balance_lrd <= Decimal("0.00")
        and SmsWalletTransaction.objects.filter(wallet=wallet).count() == 1
        and SmsWalletTransaction.objects.filter(
            wallet=wallet, reference="MOMO-SEED-28450"
        ).exists()
    ):
        wallet.balance_lrd = Decimal("28450.00")
        wallet.save(update_fields=["balance_lrd", "updated_at"])

    now = timezone.now()
    senior_high = Division.objects.filter(code="senior-high").first()
    sinkor = Campus.objects.filter(code="sinkor").first()
    specs = [
        {
            "title": "Period 2 Report Card Issuance & PTA Forum",
            "body": (
                "Dear Parents, Period 2 report cards will be distributed this Friday "
                "from 9:00 AM to 1:00 PM at the Sinkor campus auditorium."
            ),
            "audience_type": Announcement.AudienceType.PARENTS_ONLY,
            "channels": [
                Announcement.Channel.IN_APP,
                Announcement.Channel.EMAIL,
                Announcement.Channel.SMS,
            ],
            "status": Announcement.Status.PUBLISHED,
            "published_at": now - timedelta(days=2),
        },
        {
            "title": "Grade 9 & 12 WAEC Registration Clearance Deadline",
            "body": (
                "All WAEC and WASSCE candidates must settle exam registration fees "
                "with the Business Manager desk before Friday afternoon."
            ),
            "audience_type": Announcement.AudienceType.WAEC_CANDIDATES,
            "channels": [Announcement.Channel.IN_APP, Announcement.Channel.SMS],
            "status": Announcement.Status.DRAFT,
            "published_at": None,
        },
        {
            "title": "Senior High Mid-Term Science Lab Schedule",
            "body": (
                "Senior High science practicals run Monday through Wednesday after "
                "fourth period in the Sinkor laboratory."
            ),
            "audience_type": (
                Announcement.AudienceType.DIVISION
                if senior_high
                else Announcement.AudienceType.ALL_CAMPUS
            ),
            "target_division": senior_high,
            "channels": [Announcement.Channel.IN_APP],
            "status": Announcement.Status.PUBLISHED,
            "published_at": now - timedelta(days=5),
        },
        {
            "title": "Sinkor Campus Saturday Gate Maintenance",
            "body": (
                "Main Tubman Blvd gate maintenance begins Saturday at 8:00 AM. "
                "Weekend study hall students should enter through the annex gate."
            ),
            "audience_type": (
                Announcement.AudienceType.CAMPUS
                if sinkor
                else Announcement.AudienceType.ALL_CAMPUS
            ),
            "target_campus": sinkor,
            "channels": [Announcement.Channel.IN_APP, Announcement.Channel.EMAIL],
            "status": Announcement.Status.SCHEDULED,
            "scheduled_for": now + timedelta(days=3),
            "published_at": None,
        },
    ]
    announcements_created = 0
    existing_titles = set(Announcement.objects.values_list("title", flat=True))
    for spec in specs:
        if spec["title"] in existing_titles:
            continue
        Announcement.objects.create(
            **spec,
            created_by=principal,
            published_by=(
                principal if spec["status"] == Announcement.Status.PUBLISHED else None
            ),
        )
        announcements_created += 1

    inquiries_created = 0
    if not ParentInquiry.objects.exists():
        guardians = list(GuardianProfile.objects.order_by("full_name")[:3])
        for idx, guardian in enumerate(guardians):
            link = (
                StudentGuardianLink.objects.filter(guardian=guardian)
                .select_related("student")
                .first()
            )
            student = link.student if link else None
            if idx == 0:
                ParentInquiry.objects.create(
                    guardian=guardian,
                    student=student,
                    category=ParentInquiry.Category.FEES_CLEARANCE,
                    subject="Period 2 Tuition Receipt Confirmation",
                    body=(
                        "Good morning, I paid via Lonestar MTN MoMo yesterday and want "
                        "to confirm exam clearance is updated."
                    ),
                    status=ParentInquiry.Status.OPEN,
                    is_unread_by_staff=True,
                )
            elif idx == 1:
                ParentInquiry.objects.create(
                    guardian=guardian,
                    student=student,
                    category=ParentInquiry.Category.TRANSPORT,
                    subject="Sinkor Bus Route Morning Pickup Time",
                    body="Could you confirm the Congo Town junction pickup window for next week?",
                    status=ParentInquiry.Status.OPEN,
                    is_unread_by_staff=True,
                )
            else:
                reply_body = (
                    "Yes, PDF past-paper packs are already posted in Library & Books "
                    "and printed copies will be issued Monday."
                )
                inq = ParentInquiry.objects.create(
                    guardian=guardian,
                    student=student,
                    category=ParentInquiry.Category.ACADEMIC,
                    subject="WAEC Mock Exam Study Guide",
                    body="Will Grade 12 candidates receive printed past-paper booklets before mock week?",
                    status=ParentInquiry.Status.IN_REVIEW,
                    staff_reply=reply_body,
                    replied_by=principal,
                    is_unread_by_staff=False,
                )
                ParentInquiryReply.objects.create(
                    inquiry=inq,
                    author=principal,
                    author_role="principal",
                    body=reply_body,
                )
            inquiries_created += 1

    return {
        "wallet_created": wallet_created,
        "announcements": announcements_created,
        "inquiries": inquiries_created,
    }
