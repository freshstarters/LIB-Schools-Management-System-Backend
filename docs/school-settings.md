# School settings

Gojo Institute keeps one school profile, a campus list, an academic calendar, and a senior-high department catalog. The client reads and writes them at `/api/demo/v1/`.

## Who can change what

| Action | Principal | Administration | Business Manager | Registrar | Other roles |
|---|---|---|---|---|---|
| Read settings, campuses, academic years, grade levels, departments, and integration health | Yes | Yes | Yes | Yes | No |
| Change the school name, MoE registration code, campuses, academic years, and the active marking period | Yes | No | No | No | No |
| Change the LRD per USD rate, pass threshold, honor-roll threshold, grading weights, and exam clearance rules (`hold_blocks_portal_report_card`, `sem1_clearance_threshold_pct`, `sem2_clearance_threshold_pct`, `conditional_clearance_threshold_pct`) | Yes | No | Yes | No | No |
| Create / rename / delete senior-high departments | Yes | Rename only | No | No | No |

Administration is the Vice Principal for Administration. A Business Manager request that includes any Principal-only field is rejected and saves nothing. Creating or deleting a campus or an academic year is Principal-only. Administration may rename an existing department and cannot create or delete one.

## Profile and calendar

`GET` and `PATCH /api/demo/v1/settings/` return the school name, MoE registration code, exchange rate, pass threshold, honor-roll threshold, marking-period weight, semester-exam weight, the current academic year, the active marking period, and `absence_alert_trigger` (`auto` or `manual`). Absence alert trigger is Principal-only, edited on the School profile settings card, and controls whether unexcused-absence notifications queue for Celery on roll-call save or wait for a manual dispatch from Daily Attendance.

The two grading weights must sum to 100. The exchange rate must be greater than zero. The active marking period must be Period 1 through Period 6. `SEM1_EXAM` is the 3rd period exam, which is the semester 1 exam. `SEM2_EXAM` is the 6th period exam, which is the semester 2 final. Those exams have dates and cannot be the active period. Period locks are set from the gradebook (`POST /api/demo/v1/grades/periods/<id>/lock/` and `.../unlock/`), not from the calendar save. Changing the pass threshold, honor-roll threshold, or grading weights recomputes the current year’s gradebook averages and standings.

`GET` and `POST /api/demo/v1/campuses/`, and `GET`, `PATCH`, and `DELETE /api/demo/v1/campuses/<id>/`, manage campuses. Each campus has a name, address, catchment zone, a lead name, the grade levels it serves, and counts of student and teacher logins assigned to it. The last campus cannot be deleted. A campus that still has a login assigned to it cannot be deleted until those people are moved.

`GET` and `POST /api/demo/v1/academic-years/`, and `GET`, `PATCH`, and `DELETE /api/demo/v1/academic-years/<id>/`, manage years. Marking periods are nested on the year. The current year cannot be deleted. Deleting another year deletes its marking periods.

`GET /api/demo/v1/grade-levels/` lists Nursery, ABC, K1, K2, and Grade 1 through Grade 12. Each row includes `division_id` and the division display name.

## Senior-high departments

`GET` / `POST /api/demo/v1/departments/`, and `GET`, `PATCH`, and `DELETE /api/demo/v1/departments/<id>/`, manage the catalog used by Grade 10–12 classes. Seeded names are General Science, General Arts, Business, Technical & Vocational, Home Economics, Agriculture, and Visual Arts. A school may rename or add a department. Deleting a department that still has classrooms is rejected.

Gojo divisions and subjects are seeded demo rows. Settings has no catalog tab beyond departments. `GET /api/demo/v1/subjects/` is read-only; staff change which subjects a class takes through `PUT /api/demo/v1/classes/<id>/subjects/`. Division and subject create, update, and delete live on the general product at `/api/v1/divisions/` and `/api/v1/subjects/`.

The seeded profile is Gojo Institute, academic year 2026/2027, active Period 2, rate 192 LRD per 1 USD, pass 70, honor roll 85, and weights 60 and 40. Campuses are Sinkor Main Campus (Grades 1–12), Paynesville Campus (Grades 1–12), and Gardnersville Campus (Nursery, ABC, K1, and K2).

## Integration health

`GET /api/demo/v1/integrations/status/` reports `configured` or `unconfigured` for email SMTP, the SMS gateway, WhatsApp, Google Sign-In, AI Assist, Lonestar MTN MoMo, and Orange Money. The SMS sender ID is included when it is set. Provider names for AI Assist are included when set. Secrets, tokens, and passwords are never included. A missing key is `unconfigured`.

## Local population

`python manage.py seed_gojo_demo` still creates the staff logins when `DEBUG` is true and `SEED_GOJO_PASSWORD` is set. It also creates campus logins: 400 students and 12 teachers at Gardnersville, 2,400 students and 80 teachers at Paynesville, and 1,800 students and 60 teachers at Sinkor. Grace Johnson is the thirteenth Gardnersville teacher. Display names come from a fixed name pool and may repeat. Emails do not. The command then builds Student rows and classrooms, adds ID accounts `GI-<year>-0000` and `korto.flomo`, and seeds dashboard domain rows. Running the command again does not duplicate rows and does not change an existing password or display name.
