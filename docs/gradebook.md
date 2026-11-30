# Liberian 6-period gradebook

Gojo Institute records `0–100` scores for Period 1–Period 6 and both semester exams at `/api/demo/v1/grades/`. The Grades & WAEC pane’s `6-Period Gradebook` subtab is wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Instruction | Registrar / Student Affairs | Teacher | Parent / Student |
|---|---|---|---|---|---|
| Read a class sheet | Yes | Yes | Yes | Assigned subject, or every subject when homeroom | Linked children / own row |
| Save scores | Yes | Yes | No | Assigned subject only | No |
| Lock / unlock a marking period | Yes | Yes | No | No | No |

Instruction is the Vice Principal for Instruction. Student Affairs is the Vice Principal for Student Affairs. Business Manager, Administration, and Support Staff stay denied. A locked period rejects every score save, including Principal, until unlock.

## Scores and formula

`GradeEntry` is unique per student, subject, and marking period. Scores accept two decimals from `0.00` through `100.00`. A save may omit students; omitted rows stay unchanged. There is no clear control. A remark is stored with the score.

Weights and thresholds come from school settings (`marking_period_weight`, `semester_exam_weight`, `pass_threshold`, `honor_roll_threshold`). When all four slots in a semester are entered, Semester 1 is `((P1 + P2 + P3) / 3) * marking_weight/100 + Sem 1 Exam * exam_weight/100` (and Semester 2 uses P4–P6 and the Sem 2 Exam). While a semester is in progress, the average uses only the entered components rather than treating unentered future periods or exams as `0`. Subject yearly is `(Sem 1 + Sem 2) / 2` only after both semesters have started. Finished figures round to two decimals half-up.

`SubjectSummary` stores subject averages, a competition rank across scored roster students, and standing. Until the yearly exists, subject rank and standing use the started semester average. Classmates with zero entered scores in a subject have `None` for averages, rank, and standing. Once a class has any score in a subject, every roster student gets a subject row.

`TermSummary` is the overall row. Overall yearly is the unweighted mean of subject yearlies for assigned subjects that have both semesters. Overall Sem 1 is the mean of subject Sem 1 averages that exist. Class rank and enrollment status use the overall yearly only. Honor Roll writes `honor_roll`, Pass writes `active`, Fail writes `at_risk`. Withdrawn and graduated are never rewritten. A status change writes its own audit entry.

## Endpoints

`GET /api/demo/v1/grades/sheet/?classroom_id=&subject_id=&marking_period_id=` returns the period lock state, thresholds, `can_write`, `can_lock`, and one row per visible roster student: eight scores, subject and overall averages, ranks, standings, and the selected period’s remark.

`POST /api/demo/v1/grades/sheet/` saves a partial `entries` list. Out-of-range scores return `400`. A locked period returns `403` with `period_locked`. The request honors `Idempotency-Key` and `If-Unmatched-Since` (`409 SYNC_CONFLICT` with `server_record` when stale).

`POST /api/demo/v1/grades/periods/<id>/lock/` and `.../unlock/` flip `MarkingPeriod.is_locked` for the whole academic year and write an audit entry when the flag changes. `POST /api/demo/v1/grades/semesters/<1|2>/lock/` and `.../unlock/` lock or unlock all four marking periods of that semester together. The academic calendar settings save no longer accepts `is_locked`.

Every real score change, deletion, lock, unlock, and enrollment-status change writes an `AuditEvent` with old value, new value, actor, and timestamp.

## Moves and settings

A same-year classroom change keeps the student’s scores, drops subjects the new class does not teach, and recomputes both classes. Scores from another academic year stay on that year. Withdraw keeps scores on the last classroom and removes the student from the ranks. Removing a subject from a class deletes that subject’s scores for the class. Saving a new pass threshold, honor threshold, or weight pair recomputes the current academic year from raw scores.
