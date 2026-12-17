# WAEC / WASSCE & Grade 9 LJHSCE Readiness Tracker

Gojo Institute tracks Grade 9 (LJHSCE) and Grade 12 (WASSCE) exam candidates at `/api/demo/v1/waec/candidates/`. The Grades & WAEC pane’s `WAEC / WASSCE Tracker` subtab is wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Instruction | Business Manager | Registrar / Student Affairs | Teacher | Parent / Student |
|---|---|---|---|---|---|---|
| Read tracker & readiness KPIs | Yes | Yes | Yes | Yes | Assigned homeroom/subject classes | Linked children / own record |
| Sync Grade 9 & 12 roster / create / delete | Yes | Yes | No | No | No | No |
| Edit academic readiness fields | Yes | Yes | No | No | No | No |
| Edit WAEC exam fee status | Yes | No | Yes | No | No | No |
| View current invoice balance (LRD) | Yes | No | Yes | No | No | No |
| View Gradebook Yearly Avg comparison | Yes | Yes | No | Yes | Assigned classes | Linked children / own record |

Instruction is the Vice Principal for Instruction. Student Affairs is the Vice Principal for Student Affairs. Vice Principal for Administration and Support Staff stay denied (`403`).

The Business Manager opens Grades & WAEC directly on the `WAEC / WASSCE Tracker` subtab; the `6-Period Gradebook` subtab and `Year-End Promotion` action remain hidden, and gradebook endpoints stay denied.

## Readiness rules

Readiness (`ready`, `fee_pending`, `at_risk`) is recalculated automatically whenever candidate fields, exam fee status, roster syncs, or `SchoolConfig.pass_threshold` change:

1. **Academic & document checks (`at_risk` priority):**
   - `mock_avg` must be present and at least `SchoolConfig.pass_threshold` (default `70.0`).
   - `documents_complete` must be `true`.
   - For `wassce_g12` (Grade 12), `lab_practical_complete` must be `true`. For `ljhsce_g9` (Grade 9), practical labs are not required and display as `N/A`.
   - If any of these fail, `readiness_status` is `at_risk` even when the exam fee is unpaid or partial.
2. **Fee check (`fee_pending`):**
   - When academic and document checks pass and `exam_fee_status` is `unpaid` or `partial`, `readiness_status` is `fee_pending`.
3. **Exam ready (`ready`):**
   - When academic, document, and fee checks (`paid`) all pass, `readiness_status` is `ready`.

## Multi-year tracking & roster sync

`WaecCandidate` is unique per `(student, academic_year)`, allowing a student who sits LJHSCE in Grade 9 to retain that historical record when later registered for WASSCE in Grade 12.

- `GET /api/demo/v1/waec/candidates/` supports server-side pagination (`?page=&page_size=`, 50 rows per page in the tracker) and filters by `academic_year_id` (defaulting to the current school year), `campus_id`, `exam_level` (`ljhsce_g9` or `wassce_g12`), `readiness` (`ready`, `fee_pending`, `at_risk`, or `attention` for `fee_pending` + `at_risk`), `exam_fee_status`, and `q` / `search` (name, student code, or WAEC candidate number).
- Active-year queries hide withdrawn students without deleting historical rows.
- `POST /api/demo/v1/waec/candidates/sync/` (idempotent) registers missing active-roster Grade 9 and Grade 12 students for the current academic year, pre-populating `registered_subjects` from classroom `ClassSubjectAssignment` records and seeding initial `exam_fee_status` from current-year `StudentInvoice` status.
- `PATCH /api/demo/v1/waec/candidates/<id>/` enforces field-level role rules, recomputes `readiness_status`, and writes an `AuditEvent` with before/after snapshots.

## Dashboard deep-link

Clicking `Inspect WAEC` on the Principal Dashboard opens `/grades?subtab=waec&readiness=attention`, landing on the `WAEC / WASSCE Tracker` filtered to candidates needing attention.
