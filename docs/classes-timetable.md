# Classes, subjects, and the weekly timetable

Gojo Institute manages classrooms, Liberia MoE subjects, a Monday–Friday 6-period timetable with Morning and Evening clocks, teacher absences, and same-day substitutions at `/api/demo/v1/`. The Classes & Timetable pane is wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Instruction | Registrar / Student Affairs / Administration / Business Manager | Teacher | Parent / Student |
|---|---|---|---|---|---|
| Read classrooms, subjects, timetable, uncovered slots | Yes | Yes | Yes | Own assignments only | Empty list |
| Create / update / delete classrooms, subject assignments, slots, absences, substitutions | Yes | Yes | No | No | No |

Instruction is the Vice Principal for Instruction. A teacher sees a classroom when they are its homeroom teacher, a subject teacher on that classroom, a weekly slot teacher, or a substitute for one of its slots.

## Subjects

`GET /api/demo/v1/subjects/` returns the MoE catalog: Mathematics, English Language, General Science, and Social Studies as core; Physics, Chemistry, Biology, Liberian History, Literature, Economics, French, and Computer Science as electives; WAEC Practical Labs as a WAEC lab subject.

A classroom’s subject list is the full set of subjects that class’s students take. `GET` and `PUT /api/demo/v1/classes/<id>/subjects/` replace that list. Dropping a subject that still appears on a timetable slot is rejected with `400`.

## Classrooms

`GET` / `POST /api/demo/v1/classes/`, and `GET` / `PATCH` / `DELETE /api/demo/v1/classes/<id>/`, manage sections. Each classroom has a campus, academic year, grade level, section name, session (`morning` or `evening`), optional department (required for Grade 10–12), optional homeroom teacher, capacity, and home room label. The display name is the grade plus section when a section is set, and for senior high the department (for example `Grade 11 · General Science` when the section is blank).

Evening is allowed for Grade 1 through Grade 12. Early childhood grades stay Morning. Nursery through Grade 9 reject a department. Grade 10–12 require one. Section uniqueness is per campus, year, grade, section, and department, so two Grade 11 rooms may exist when their departments differ.

Deleting a classroom cascades its subject assignments, timetable slots, and substitutions. Teacher absences are not deleted.

`GET /api/demo/v1/classes/teachers/?campus=` lists active demo users with the teacher role for pickers.

`seed_gojo_demo` (and `ensure_classrooms` when Classes opens) builds the seeded pattern: Nursery through Grade 9 keep sections A and B with no department. Grade 10 and Grade 12 on Paynesville and Sinkor are General Science and General Arts with a blank section. Grade 11 on both senior campuses has one class per seeded department (General Science, General Arts, Business, Technical & Vocational, Home Economics, Agriculture, Visual Arts), also with a blank section. The only Evening class is Paynesville Grade 11 General Science; Sinkor has no evening class. Gardnersville keeps its early-childhood A/B rooms.

## Sessions and period clocks

Morning periods run fifty minutes each: 08:00–08:50, 09:00–09:50, 10:00–10:50, then Break 10:50–11:20, then 11:20–12:10, 12:15–13:05, and 13:10–14:00. Evening periods run 17:00–17:50 through 22:00–22:50 with no break row. Classroom payloads include `period_times` and `break` for the client grid.

## Weekly timetable

`GET` / `POST /api/demo/v1/timetable/`, and `PATCH` / `DELETE /api/demo/v1/timetable/<id>/`, manage slots. Filter with `?classroom=` or `?teacher=`.

Each slot has a classroom, day (`monday`–`friday`), period `1`–`6`, a subject already assigned to that classroom, an optional teacher, and a room label. Free periods have no slot.

Saving a slot returns `400` when the teacher or non-blank room label is already used on the same campus for that day and period. Conflict messages name the day, period (for example `Monday 2nd Period`), and the other classroom.

## Uncovered slots, absences, and substitutions

`GET /api/demo/v1/timetable/uncovered/?date=` lists slots for that weekday (default: today in `Africa/Monrovia`) where the teacher is missing or marked absent and no substitute is assigned. The response includes `count`.

`POST /api/demo/v1/timetable/absences/` upserts an absence for a teacher and date. `DELETE /api/demo/v1/timetable/absences/?teacher=&date=` (or `?id=`) clears it.

`GET` / `POST /api/demo/v1/timetable/substitutions/` log a substitute for a slot and date. The substitute cannot be the permanent teacher and cannot already be teaching or substituting that period. Assigning a substitute removes that slot from the uncovered list for that date. A null-teacher slot may receive a same-day substitute without an absence row.

## Client

The Classes & Timetable pane has Classrooms and Weekly Timetable subtabs, a classroom inspector for identity and subject assignments, a slot editor modal, and an uncovered-slot workflow for absences and substitutes. Session badges appear on the classroom list. Teachers do not see create or substitute controls.
