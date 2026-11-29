# Daily attendance register

Gojo Institute records morning classroom roll call at `/api/demo/v1/attendance/`. The Daily Attendance pane is wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Registrar | Teacher | Parent / Student |
|---|---|---|---|---|
| Read summary / class register | Yes | Yes | Homeroom or subject teacher on that class | Linked children / own record only |
| Save roll call | Yes | Yes | Homeroom or subject teacher on that class | No |
| Unlock a locked session | Yes | Yes | No | No |
| Dispatch pending absence alerts | Yes | Yes | No | No |

Teachers who are only on a timetable slot or acting as a substitute cannot submit attendance for that class (`403`).

## Sessions and records

`AttendanceSession` is unique per classroom and date. The first successful bulk save sets `taken_by` and `locked_at`. While locked, any further bulk save returns `409` with `attendance_locked` until Principal/Registrar unlocks the session. Unlock clears `locked_at`; the next successful save locks again.

`AttendanceRecord` is unique per `(session, student)` with status `Present`, `Late`, `Absent`, or `Excused`, optional `arrival_time`, and optional `remark`.

`POST /api/demo/v1/attendance/bulk/` requires a status for every `active`, `honor_roll`, and `at_risk` student currently in the classroom. Partial batches are rejected. The request honors `Idempotency-Key`.

`GET /api/demo/v1/attendance/summary/?date=&campus=&classroom=` returns campus attendance rate, status counters, pending alert student count, lock state, and per-student marks for the selected class.

`POST /api/demo/v1/attendance/sessions/<id>/unlock/` clears the lock (office roles).

`POST /api/demo/v1/attendance/alerts/dispatch/` drains pending alerts for an optional date and campus (office roles).

## Rollups

Attendance percentage is `(Present + Late + Excused) / marked_days × 100`, rounded to one decimal.

- `Student.attendance_pct` uses the marking period that contains the latest session date (falling back to the school’s active period).
- `Student.yearly_attendance_pct` uses the current academic year and is exposed as `yearly_avg_pct` on student payloads.

Campus daily rate counts only **locked** sessions for that campus and date.

## Absence alerts

When a student becomes `Absent`, the service queues up to two `AbsenceAlert` rows for the primary guardian:

- `sms` when `sms_consent` is true and a phone is present
- `email` when `email_consent` is true and an email is present

Re-alert rules: one pending/dispatched episode per record and channel. Leaving `Absent` skips pending rows. A dispatched alert is not resent.

`SchoolConfig.absence_alert_trigger` is `auto` (default) or `manual`. Auto schedules Celery `demo.dispatch_absence_alerts` after save. When the broker URL is missing, alerts stay `pending` and the bulk response sets `alerts_dispatch_deferred=true`. Manual mode leaves alerts pending until the Attendance toolbar dispatch action.

SMS delivery uses the shared `deliver(..., channel="sms")` path and fails closed as `NotificationLog.UNCONFIGURED` until the SMS gateway story. Email uses the existing SMTP fail-closed rules.

## Seed

`seed_gojo_demo` locks today’s register for the first classroom with a roster on each campus (Gardnersville Nursery A, Sinkor Grade 1A, and Paynesville Grade 1A under the seeded sort). A second run does not add duplicate attendance records.

## Frontend

The Attendance pane uses Campus / Classroom / Date selectors (`Select`, `DatePicker`), unmarked draft rows, status pills, optional Late `HH:MM` arrival, remarks, Mark All Present, Save Roll Call, Unlock, and Send absence alerts. A new `Idempotency-Key` is used whenever the draft payload changes after unlock or save.
