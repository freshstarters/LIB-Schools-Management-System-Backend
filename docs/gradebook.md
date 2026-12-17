# Liberian 6-period gradebook

Gojo Institute records `0–100` scores for Period 1–Period 6 and both semester exams at `/api/demo/v1/grades/` and generates printable PDF report cards, Senior High transcripts, class grade sheets, and bulk class ZIP exports at `/api/demo/v1/reports/`. The Grades & WAEC pane’s `6-Period Gradebook` subtab is wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Instruction | Registrar / Student Affairs | Teacher | Parent / Student |
|---|---|---|---|---|---|
| Read a class sheet | Yes | Yes | Yes | Assigned subject, or every subject when homeroom | Linked children / own row |
| Read All-Subjects matrix | Yes | Yes | Yes | Homeroom teacher only | Linked children / own row |
| Save or clear scores | Yes | Yes | No | Assigned subject only | No |
| Lock / unlock a marking period | Yes | Yes | No | No | No |
| Download report card / transcript PDF | Yes | Yes | Yes | Assigned or homeroom class | Linked children / own row (subject to clearance hold and locked periods) |
| Export bulk class ZIP | Yes | Yes | Yes | Homeroom teacher only | No |

Instruction is the Vice Principal for Instruction. Student Affairs is the Vice Principal for Student Affairs. Business Manager, Administration, and Support Staff stay denied. A locked period rejects every score save or clear, including Principal, until unlock.

## Scores, clearing, and formula

`GradeEntry` is unique per student, subject, and marking period. Scores accept two decimals from `0.00` through `100.00`. A save may omit students; omitted rows stay unchanged. Passing `score: null` (or clearing a previously entered score in the gradebook) deletes that `GradeEntry`, writes a `grade_delete` `AuditEvent` with the prior score, and recomputes `SubjectSummary` and `TermSummary`. A remark is stored with the score.

Weights and thresholds come from school settings (`marking_period_weight`, `semester_exam_weight`, `pass_threshold`, `honor_roll_threshold`). When all four slots in a semester are entered, Semester 1 is `((P1 + P2 + P3) / 3) * marking_weight/100 + Sem 1 Exam * exam_weight/100` (and Semester 2 uses P4–P6 and the Sem 2 Exam). While a semester is in progress, the average uses only the entered components rather than treating unentered future periods or exams as `0`. Subject yearly is `(Sem 1 + Sem 2) / 2` only after both semesters have started. Finished figures round to two decimals half-up.

`SubjectSummary` stores subject averages, a competition rank across scored roster students, and standing. Until the yearly exists, subject rank and standing use the started semester average. Classmates with zero entered scores in a subject have `None` for averages, rank, and standing. Once a class has any score in a subject, every roster student gets a subject row.

`TermSummary` is the overall row. Overall yearly is the unweighted mean of subject yearlies for assigned subjects that have both semesters. Overall Sem 1 is the mean of subject Sem 1 averages that exist. Class rank and enrollment status use the overall yearly only. Honor Roll writes `honor_roll`, Pass writes `active`, Fail writes `at_risk`. Withdrawn and graduated are never rewritten. A status change writes its own audit entry.

## Gradebook endpoints & UX

`GET /api/demo/v1/grades/sheet/?classroom_id=&subject_id=&marking_period_id=` returns the period lock state, thresholds, `can_write`, `can_lock`, and one row per visible roster student: eight scores, subject and overall averages, ranks, standings, and the selected period’s remark.

`GET /api/demo/v1/grades/matrix/?classroom_id=` returns the `All Subjects (Weighted Avg)` classroom matrix with each assigned subject’s weighted average alongside overall semester, yearly, rank, and standing columns.

`POST /api/demo/v1/grades/sheet/` saves a partial `entries` list (or clears entries with `score: null`). Out-of-range scores return `400`. A locked period returns `403` with `period_locked`. The request honors `Idempotency-Key` and `If-Unmatched-Since` (`409 SYNC_CONFLICT` with `server_record` when stale).

`POST /api/demo/v1/grades/periods/<id>/lock/` and `.../unlock/` flip `MarkingPeriod.is_locked` for the whole academic year and write an audit entry when the flag changes. `POST /api/demo/v1/grades/semesters/<1|2>/lock/` and `.../unlock/` lock or unlock all four marking periods of that semester together.

Unsaved edits in `GradesScreen` trigger a confirmation dialog before switching classroom, subject, marking period, subtab, or navigating to another pane or student record, as well as a browser `beforeunload` warning. `GET /api/demo/v1/academic-years/` exposes `active_marking_period_id` and per-period `is_active` flags so the gradebook defaults to the school's active marking period (falling back to the first unlocked period) and labels periods with `(Active)` and `(Locked)` indicators. Clicking a student name in `GradesScreen` or `AttendanceScreen` opens `/students/<id>`, and `StudentInspectorDrawer` attendance and yearly-average tiles deep-link back to the student’s classroom register and gradebook.

## Report cards, transcripts, and bulk exports

- `GET /api/demo/v1/reports/student/<id>/report-card.pdf`: Generates a branded Gojo Institute Liberian Report Card PDF (school crest, student and campus info, P1–P6 + Sem 1/2 + Yearly table, attendance summary, conduct remarks, grading scale legend, and Principal/Homeroom signature lines). Supports optional `?scope=annual|semester_1|semester_2|period` and `?marking_period_id=`, selectable in both the Gradebook toolbar (`?report_scope=`) and `StudentInspectorDrawer`. Parent and Student callers see only locked (published) periods. When `hold_blocks_portal_report_card` is enabled on `SchoolConfig`, Parent and Student downloads are withheld (`403 clearance_hold`) while `ExamClearance = Hold`, while internal staff downloads remain permitted.
- `GET /api/demo/v1/reports/student/<id>/transcript.pdf`: Generates an Official Senior High Cumulative Transcript (Grades 10–12) in chronological order with a note for any unrecorded Senior High grade levels, cumulative average, WAEC readiness summary, and Registrar/Principal signatures. Accessible from both `StudentInspectorDrawer` and the Gradebook `Transcript` action for Senior High classrooms.
- `GET /api/demo/v1/reports/class/<id>/grade-sheet.csv` and `.../grade-sheet.pdf`: Exports the single-subject or All-Subjects class grade sheet for Ministry of Education inspection.
- `POST /api/demo/v1/reports/class/<id>/bulk-report-cards/`, `GET /api/demo/v1/reports/jobs/?classroom_id=`, and `GET /api/demo/v1/reports/jobs/<job_id>/`: Queues a Celery task that renders all active roster report cards plus `manifest.csv` into a ZIP archive stored in configured private object storage (S3/R2, or local media when `DEBUG=True` and `STORAGE_BACKEND=local`) and returns a presigned download URL upon completion. The Gradebook loads recent export jobs for the selected classroom so completed ZIP downloads survive page refreshes. Missing Redis broker or object storage configuration fails closed (`503`).

## Year-end promotion & academic-year rollover

- **Roles:** Principal, Registrar, and Vice Principal for Instruction can preview and execute year-end promotions and clone prior-year classroom/subject structures. Only the Principal can switch the active `AcademicYear` during execution.
- **Classification rules:** Evaluates active students in `from_year` against a configurable `pass_threshold` (default `70.00%` from `SchoolConfig`) and assigned core subjects (`mathematics` and `english-language`):
  - **Grade 12:** Yearly average `>= pass_threshold` with core subjects passing recommends `Graduated`; otherwise `Retained`.
  - **Nursery–Grade 11:** Yearly average `>= pass_threshold` with core subjects passing recommends `Promoted`; `>= pass_threshold` with failed core subject(s) or borderline `pass_threshold - 5` to `< pass_threshold` (`65.00–69.99%`) recommends `Probation / Summer School`; below `pass_threshold - 5` or incomplete averages recommend `Retained`.
- **Overrides & grade-skipping:** Any manual outcome override or target classroom grade-level change (such as accelerated double promotion) requires a written `override_reason` and writes a `promotion_override` `AuditEvent`.
- **Structure cloning & atomic execution:** `POST /api/demo/v1/academic-years/<id>/clone-structure/` idempotently copies classrooms and `ClassSubjectAssignment` rows from the prior academic year. `GET /api/demo/v1/promotions/preview/?from_year=&to_year=&status=all|pending|decided&q=&page=&page_size=` returns recommended outcomes, target classrooms, and 50-row paginated results (supporting searchable `pending` and `decided` Promotion Decision history views, with manual overrides preserved across page turns in the wizard). `POST /api/demo/v1/promotions/execute/` atomically records `PromotionDecision` rows (enforcing one decision per student per `from_academic_year`, returning `409 already_promoted` on duplicate attempts with a new `Idempotency-Key`), updates student classroom/status (`graduated`, `active`, or `at_risk` for probation/retained), and optionally activates the target academic year.
