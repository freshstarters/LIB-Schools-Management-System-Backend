"""Idempotent family-grouped Guardian backfill for seeded Gojo students."""

import uuid

from django.db import transaction

from demo.models import GuardianProfile, Student, StudentGuardianLink

FIRST_NAMES = (
    "Helena",
    "Moses",
    "Korto",
    "Samuel",
    "Rebecca",
    "Joseph",
    "Comfort",
    "David",
    "Martha",
    "George",
    "Esther",
    "William",
    "Hawa",
    "Prince",
    "Watta",
    "Emmanuel",
    "Lorpu",
    "Bendeh",
)
OCCUPATIONS = (
    "Trader",
    "Civil Servant",
    "Nurse",
    "Teacher",
    "Driver",
    "Accountant",
    "Merchant",
    "Technician",
)
RELATIONSHIPS = ("mother", "father", "mother", "father", "guardian")
FAMILY_SIZES = (2, 1, 3, 2, 1, 2)
BATCH = 500


def seed_family_guardians():
    """Link every unlinked student to a family GuardianProfile (1-3 siblings per family)."""
    unlinked = list(
        Student.objects.filter(guardian_links__isnull=True)
        .select_related("campus")
        .order_by("campus_id", "student_code")
    )
    if not unlinked:
        return {"guardians_created": 0, "links_created": 0}

    existing_count = GuardianProfile.objects.count()
    guardians = []
    links = []
    idx = 0
    family_idx = 0
    while idx < len(unlinked):
        size = FAMILY_SIZES[family_idx % len(FAMILY_SIZES)]
        siblings = unlinked[idx : idx + size]
        idx += size
        first_student = siblings[0]
        surname = (first_student.full_name or "Flomo").split()[-1]
        first_name = FIRST_NAMES[(existing_count + family_idx) % len(FIRST_NAMES)]
        phone_seq = 500000 + existing_count + family_idx
        carrier = "77" if family_idx % 2 == 0 else "88"
        phone = f"+231{carrier}5{phone_seq:06d}"
        zone = (
            first_student.catchment_zone
            or (first_student.campus.catchment_zone if first_student.campus_id else "")
            or "Sinkor & Central"
        )
        guardian = GuardianProfile(
            id=uuid.uuid4(),
            full_name=f"{first_name} {surname}",
            phone=phone,
            whatsapp_phone=phone if family_idx % 3 != 0 else "",
            residential_zone=zone,
            occupation=OCCUPATIONS[family_idx % len(OCCUPATIONS)],
            sms_consent=(family_idx % 4 != 0),
            email_consent=False,
            status=GuardianProfile.Status.ACTIVE,
        )
        guardians.append(guardian)
        relationship = RELATIONSHIPS[family_idx % len(RELATIONSHIPS)]
        for child in siblings:
            links.append(
                StudentGuardianLink(
                    id=uuid.uuid4(),
                    student=child,
                    guardian=guardian,
                    relationship=relationship,
                    is_primary=True,
                    is_financial_responsible=True,
                )
            )
        family_idx += 1

    with transaction.atomic():
        for start in range(0, len(guardians), BATCH):
            GuardianProfile.objects.bulk_create(guardians[start : start + BATCH])
        for start in range(0, len(links), BATCH):
            StudentGuardianLink.objects.bulk_create(links[start : start + BATCH])

    return {"guardians_created": len(guardians), "links_created": len(links)}
