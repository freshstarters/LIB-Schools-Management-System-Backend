# Admissions Pipeline

The Admissions Pipeline tracks prospective Nursery–Grade 12 students at Gojo Institute from initial inquiry through placement testing, acceptance, and atomic enrollment.

## Pipeline Stages & Archive Statuses

- **Active Stages (Kanban Board):**
  1. `inquiry` — Inquiry
  2. `application` — Application Submitted
  3. `placement_test` — Placement Test
  4. `accepted` — Accepted
  5. `enrolled` — Enrolled
- **Archive Statuses:**
  - `waitlisted` — Waitlisted
  - `declined` — Declined

Both active and archived records are searchable and viewable in the Table subtab, and archived applicants can be toggled on the Board view.

## Role Access & Campus Scoping

- **Principal & Registrar:** Full create, read, update, stage transition, enrollment, and delete access (scoped to assigned campuses when campus-restricted).
- **Business Manager:** Read-only access to the pipeline and applicant details.
- **Other Roles:** No access (`403 Forbidden`).

## Atomic Conversion to Enrolled Student

Moving an applicant to `enrolled` or confirming **Enroll Applicant** executes a single atomic database transaction (`demo/service/admissions_service.py`):

1. Locks the `AdmissionApplicant` row and verifies it is not already enrolled (`400 already_enrolled`) or archived (`400 archived_applicant`). Enrollment requires the applicant to be in `accepted` unless `accept_and_enroll=true` is explicitly confirmed.
2. Resolves the target `Classroom` for the applicant's campus, grade level, and active academic year, surfacing seat usage (`enrolled_count / capacity`) and failing cleanly (`400 no_classroom`) if no matching section exists.
3. Links an existing `GuardianProfile` (matched by normalized `+231` phone or explicit `guardian_id`) or creates a new guardian record.
4. Allocates the next sequential `GI-YYYY-NNNN` student code, creates the `Student` record (`is_waec_candidate` set automatically for Grade 9 and Grade 12), and creates the primary financially responsible `StudentGuardianLink`.
5. Generates the initial annual `StudentInvoice` using division-based Liberian LRD defaults (editable before confirmation) and snapshots `SchoolConfig.lrd_per_usd`.
6. Updates `AdmissionApplicant.stage = "enrolled"`, links `converted_student`, and records an `AuditEvent`.

## API Endpoints (`/api/demo/v1/admissions/`)

- `GET /api/demo/v1/admissions/` — List applicants with stage counts, permissions, and filters (`q`, `campus_id`, `grade_level_id`, `stage`, `archive`).
- `POST /api/demo/v1/admissions/` — Create a new applicant (idempotent).
- `GET /api/demo/v1/admissions/<applicant_id>/` — Fetch applicant detail, matching classrooms with seat counts, matched guardian by phone, division fee defaults, and enrollment summary.
- `PATCH /api/demo/v1/admissions/<applicant_id>/` — Update applicant profile, placement test score, or notes.
- `DELETE /api/demo/v1/admissions/<applicant_id>/` — Remove a non-enrolled applicant.
- `POST /api/demo/v1/admissions/<applicant_id>/stage/` — Transition an applicant's stage (moving to `enrolled` runs atomic enrollment; idempotent).
- `POST /api/demo/v1/admissions/<applicant_id>/enroll/` — Atomically enroll an applicant into a student, guardian, classroom, and initial invoice (idempotent).

## Frontend Workspace

- **Screen:** `src/screens/AdmissionsScreen.tsx` (`/admissions` and `/admissions/:applicantId`)
- **Subtabs:** Synchronized **Board** (5-column drag-and-drop Kanban) and **Table** views backed by the same live API state.
- **Modals & Drawer:** `+ New Applicant` modal, slide-over `ApplicantInspectorDrawer`, and `EnrollApplicantModal` with classroom seat capacity indicators, guardian match confirmation, and LRD/USD invoice preview.
- **Global Search:** Matching applicants appear in global search for authorized roles and deep-link to `/admissions/:applicantId`.

## Local Seed

`python manage.py seed_gojo_demo` (when `DEBUG=True` and `SEED_GOJO_PASSWORD` is set) seeds idempotent `AdmissionApplicant` rows across every stage (`inquiry`, `application`, `placement_test`, `accepted`, `enrolled` linked to a converted student, `waitlisted`, and `declined`) on valid campus and grade pairs, including an `accepted` applicant targeting Paynesville Grade 11 (Evening). Re-running the command repairs invalid seed placements without duplicating rows.
