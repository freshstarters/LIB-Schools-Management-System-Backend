# Library & Textbooks

Gojo Institute manages campus textbook inventory, PDF study materials with grade and department access controls, atomic copy issuance and return, and overdue tracking.

## Roles & Access

| Action | Principal | Support Staff (Librarian) | Teacher | Registrar / VP Instruction / VP Student Affairs | Parent | Student |
|---|---|---|---|---|---|---|
| Browse Library Catalog | Yes | Yes (campus-scoped) | Yes | Yes | Own children's campus | Own campus |
| Create / Edit / Delete Catalog Books | Yes | Yes (campus-scoped) | No | No | No | No |
| Issue & Return Book Copies | Yes | Yes (campus-scoped) | No | No | No | No |
| View Circulation & Overdue Loans | Yes | Yes (campus-scoped) | Assigned students & own loans | Yes | Linked children only | Own loans only |
| Upload PDF Study Materials | Yes | Yes (any subject/grade) | Assigned subject, grade & department only | No | No | No |
| View & Download PDF Materials | Yes | Yes | Yes | Yes | Linked children's grade & department | Own grade & department (`403` otherwise) |

## Book & Textbook Catalog

`GET` and `POST /api/demo/v1/library/books/`, and `GET`, `PATCH`, and `DELETE /api/demo/v1/library/books/<id>/`, manage `LibraryBook` records per campus (`code`, `title`, `author`, `subject`, `grade_level`, `total_copies`, `available_copies`, `shelf_location`).

- `(campus, code)` is unique within each campus.
- Database and service checks guarantee `0 <= available_copies <= total_copies` and prevent reducing `total_copies` below currently issued copies or deleting books that have loan history.

## Transactional Circulation & Overdue Tracking

`GET` and `POST /api/demo/v1/library/loans/` and `POST /api/demo/v1/library/loans/<id>/return/` track `LibraryLoan` records (`ISSUED`, `RETURNED`, `OVERDUE`) for student (`borrower_student`) and staff (`borrower_staff`) borrowers.

- **Atomic issuance:** Locks the `LibraryBook` row inside `transaction.atomic()` (`select_for_update()`), rejects issuance (`400`, `no_copies_available`) when `available_copies == 0`, decrements `available_copies`, and writes an `AuditEvent`.
- **Guardrails:** Enforces same-campus borrowing, blocks duplicate active loans of the same title to the same borrower, and flags existing overdue loans (`borrower_other_overdue_count`) with an inline warning in the Issue Copy modal.
- **Atomic return:** Locks the loan and book rows, rejects already-returned loans (`400`), increments `available_copies` up to `total_copies`, sets `status = RETURNED` and `returned_at`, and logs an `AuditEvent`.
- **Overdue tracking:** Open `ISSUED` loans with `due_date < today` (in `Africa/Monrovia`) automatically transition to `OVERDUE`. Overdue loans surface in the Library KPI cards, the `Overdue Only` filter, the `StudentInspectorDrawer` header badge and `Library` subtab (`active_loans_count`, `overdue_loans_count`), and the Student Portal.

## PDF Study Materials

`GET` and `POST /api/demo/v1/library/materials/`, `DELETE /api/demo/v1/library/materials/<id>/`, and `GET /api/demo/v1/library/materials/<id>/file/` store and serve `LibraryMaterial` PDFs (`.pdf`, `%PDF-` header validation, max 20 MB) through Django's configured storage (`local` in development, private S3/R2 in production).

- **Upload scoping:** Principal and Support Staff (Librarian) can upload for any subject, grade level, and optional Senior High department. Teachers can upload only for subjects, grades, and (when set) departments matching their `ClassSubjectAssignment` or `TimetableSlot` records.
- **Student & Parent scoping:** Below Grade 10, `department` must be `null`. From Grade 10–12, `department` is optional (`null` applies to all departments in that grade; a specific department restricts access to students enrolled in that department). Requests by students or parents for mismatched grades or departments return `403`.
- **View vs. Download:** `GET /api/demo/v1/library/materials/<id>/file/` streams `application/pdf` inline by default, or as an attachment when `?download=1` is passed.

## Local Seed

`python manage.py seed_gojo_demo` (when `DEBUG=True` and `SEED_GOJO_PASSWORD` is set) idempotently seeds campus catalog books, `ISSUED` and `OVERDUE` `LibraryLoan` records, and ~304 lightweight `LibraryMaterial` PDFs spanning Nursery–Grade 12, subjects, and all seven Senior High departments (including Grade 11 subject + department PDFs). Seeded PDFs are written strictly to local `MEDIA_ROOT/library/materials/seed/` without uploading to object storage, and `DEBUG`-only local reads allow viewing and downloading them while real staff uploads continue using the configured storage backend.
