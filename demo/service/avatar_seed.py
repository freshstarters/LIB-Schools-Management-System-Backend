"""Lightweight deterministic PNG profile avatar generator for local seeds."""

import struct
import zlib

from django.core.files.base import ContentFile
from django.db.models import Q

from core.integrations.storage import media_storage
from core.models import User
from demo.models import Student

PALETTE = (
    (37, 99, 235),
    (5, 150, 105),
    (79, 70, 229),
    (13, 148, 136),
    (217, 119, 6),
    (225, 29, 72),
    (71, 85, 105),
    (124, 58, 237),
)
BATCH = 500


def _png_chunk(chunk_type, data):
    chunk = chunk_type + data
    return struct.pack("!I", len(data)) + chunk + struct.pack("!I", zlib.crc32(chunk) & 0xFFFFFFFF)


def build_avatar_png_bytes(bg_rgb, size=32):
    """Build a minimal 32x32 RGB PNG with a soft circular ring motif."""
    r, g, b = bg_rgb
    highlight = (min(255, r + 48), min(255, g + 48), min(255, b + 48))
    center = (size - 1) / 2.0
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            dx = x - center
            dy = y - center
            dist_sq = dx * dx + dy * dy
            if 30.0 <= dist_sq <= 56.0 or (dist_sq <= 16.0 and dy < 0):
                row.extend(highlight)
            else:
                row.extend(bg_rgb)
        rows.append(bytes(row))
    raw = b"".join(rows)
    ihdr = struct.pack("!IIBBBBB", size, size, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw, level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _ensure_palette_files(prefix):
    storage = media_storage()
    keys = []
    for idx, rgb in enumerate(PALETTE):
        key = f"{prefix}/seeded/avatar-{idx:02d}.png"
        if not storage.exists(key):
            payload = ContentFile(build_avatar_png_bytes(rgb))
            payload.content_type = "image/png"
            storage._save(key, payload) if hasattr(storage, "_save") else storage.save(key, payload)
        keys.append(key)
    return keys


def seed_profile_avatars():
    """Assign lightweight generated PNG avatars to seeded users and students."""
    user_keys = _ensure_palette_files("avatars")
    student_keys = _ensure_palette_files("students/photos")

    users = list(
        User.objects.filter(avatar="")
        .filter(Q(app_scope=User.AppScope.DEMO) | Q(email="dev@gojo.test"))
        .order_by("id")
    )
    for idx, user in enumerate(users):
        user.avatar.name = user_keys[idx % len(user_keys)]
    if users:
        User.objects.bulk_update(users, ["avatar"], batch_size=BATCH)

    students = list(Student.objects.filter(photo="").order_by("student_code"))
    for idx, student in enumerate(students):
        student.photo.name = student_keys[idx % len(student_keys)]
    if students:
        Student.objects.bulk_update(students, ["photo"], batch_size=BATCH)

    return {"users_updated": len(users), "students_updated": len(students)}
