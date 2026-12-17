# Students directory

Gojo Institute keeps the student roster, welfare & authorized pickup list, and conduct notes at `/api/demo/v1/students/`. The Students Directory pane is wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Registrar | Student Affairs | Business Manager / Support / Instruction / Administration | Teacher |
|---|---|---|---|---|---|
| List / open students | Yes | Yes | Yes | Yes (read) | Assigned classrooms only |
| Enroll / update profile / withdraw | Yes | Yes | No | No | No |
| Open account / invite / reset password | Yes | Yes | No | No | No |
| Welfare & authorized pickup | Yes | Yes | Yes | Read | Homeroom teacher of that student (or `last_homeroom_teacher` after withdraw) |
| Conduct notes | Yes | Yes | Yes | Read | Assigned classrooms only; otherwise `403` |

Student Affairs is the Vice Principal for Student Affairs.

Assigned classrooms match the Classes pane rule: homeroom, subject teacher, or timetable teacher.

## Student records

`POST /api/demo/v1/students/` enrolls a student (full name, campus, classroom, date of birth, gender; catchment, optional email, and optional `+231` phone). The server allocates a unique `GI-YYYY-NNNN` code for the Monrovia calendar year. The student's session follows their classroom (`morning` or `evening`). Grade 10–12 students inherit the classroom department. The Enroll Student modal starts the Campus select on the signed-in user's campus when their highest role is campus-scoped; a school-wide membership keeps the first campus in the list.

The principal or the registrar may open a direct account (`POST /students/<id>/account/` with `password`), send a 72-hour invite when an email is present (`POST /students/<id>/send-invite/`), or reset a password (`POST /students/<id>/reset-password/` with `mode=password` or `mode=link`). Sign-in uses the student ID when no email is set. Portal status is derived: `inactive` (withdrawn or graduated), `invited`, `active`, or `not_invited`.

Statuses: `active`, `honor_roll`, `at_risk`, `withdrawn`, `graduated`. WAEC candidacy is a separate `is_waec_candidate` flag (Grade 9 / Grade 12 only; cleared when the classroom is not those grades). Once a student has a finished yearly overall in the gradebook, Honor Roll writes `honor_roll`, Pass writes `active`, and Fail writes `at_risk`. Withdrawn and graduated are never rewritten by grades.

Withdraw sets status to `withdrawn`, clears `current_classroom`, and snapshots `last_homeroom_teacher` from the previous homeroom.

The directory shows the primary guardian's name and phone. Enroll and the profile inspector can set `primary_guardian_id`. An existing link becomes the only primary. A guardian who is not yet linked is linked as relationship `guardian` and set primary. An empty value clears the primary flag and leaves the other links in place.

`attendance_pct` and `yearly_avg_pct` are cached from the Daily Attendance register (period and academic-year rollups). Until a student has marked sessions they stay `null` and the UI shows `—`. Exam clearance and LRD balance remain `null` until those domains ship. The summary cards Visible Students, Honor Roll (≥85%), At Risk (<70%), and Exam Cleared follow that rule: only the visible-student count is live from enrollment status; honor-roll / at-risk cards still use status flags, and Exam Cleared stays `—` until invoices exist.

## Filters and summary

`GET /api/demo/v1/students/` supports `q`, `campus`, `division`, `grade`, `classroom`, `status`, and pagination (`page`, `page_size`).

The default list (no status filter) is Active + Honor Roll + At Risk. Status `waec_candidate` filters `is_waec_candidate=true`. Withdrawn / Graduated appear only when selected.

The response includes a `summary` object: `total`, `at_risk`, `waec_candidates`, `honor_roll` for the default-visible set under the same non-status filters.

## Welfare, pickup, conduct

- `GET` / `PUT /students/<id>/welfare/`
- `GET` / `POST /students/<id>/pickups/`, `PATCH` / `DELETE .../pickups/<pickup_id>/` — Liberian phones normalize to `+231…`
- `GET` / `POST /students/<id>/conduct/` — types Merit / Incident / Homeroom Note; severity Low / Medium / High

## Photos and object storage

Student photos use the default Django storage backend from `STORAGE_BACKEND`:

- `s3` — private Cloudflare R2 / S3 objects; API returns a ~24-hour presigned GET URL as `photo_url`
- `local` — only when `DEBUG=True`

Missing S3 credentials fail closed with `ImproperlyConfigured`. Run `manage.py` from the backend project directory so `.env` loads (`DATABASE_URL` on Postgres `127.0.0.1:5433`, storage keys, and the rest).

## Frontend

The Students pane owns its header. Opening a student navigates to `/students/<id>` so refresh and shared links reopen the same inspector (Profile & Academics, Welfare & Pickup, Conduct & Notes).

## Seed and backfill

`seed_gojo_demo` calls `backfill_demo_students` after the emailed population, so a fresh seed already has Student rows, homerooms, and round-robin classroom assignments (including all seven Grade 11 departments on Paynesville and Sinkor). It also adds `Satta Kamara` (`GI-<year>-0000`) on Paynesville Grade 11 General Science.

Existing demo `role=student` users that were created without a roster can still be repaired with:

```bash
python manage.py backfill_demo_students
```

That command is idempotent on `Student.user`. It restores each campus’s seeded `grades_served` (Gardnersville stays Nursery/ABC/K1/K2; Sinkor and Paynesville stay Grades 1–12), creates the seeded classroom pattern for those grades, removes out-of-scope rooms, assigns campus-matched homeroom teachers, and creates or reassigns Student rows with age-appropriate dates of birth.

`seed_gojo_demo` also generates lightweight deterministic PNG profile avatars for seeded demo `User` (`avatar_url`) and `Student` (`photo_url`) records, served via `MEDIA_URL` in `DEBUG` mode and rendered in circular (`rounded-full`) frames across the shell, student directory, and `StudentInspectorDrawer`. `StudentInspectorDrawer` also includes a Report Card scope picker (`Annual`, `Semester 1`, `Semester 2`, `Period`) alongside the Senior High Official Transcript download.
