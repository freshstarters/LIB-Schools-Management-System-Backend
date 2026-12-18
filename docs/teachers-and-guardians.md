# Teachers, staff, and guardians

Gojo Institute keeps the faculty directory and guardian contacts at `/api/demo/v1/teachers/` and `/api/demo/v1/parents/`. The Teachers & Staff and Parents & Guardians panes are wired to these endpoints with no fixture fallback.

## Who can do what

| Action | Principal | Administration | Registrar | Business Manager | Teacher | Support |
|---|---|---|---|---|---|---|
| List / open staff | Yes | Yes | Yes | Yes | Yes | Yes |
| Create staff | Yes | No | No | No | No | No |
| Update / invite / deactivate staff | Yes | Yes | No | No | No | No |
| Open staff account | Yes | No | No | No | No | No |
| Reset staff password | Yes | Yes | No | No | No | No |
| List / open guardians | Yes | No | Yes | Yes | Assigned classrooms only | Yes |
| Create / update / link / invite / deactivate guardians | Yes | No | Yes | No | No | No |
| Open parent account / reset parent password | Yes | No | Yes | No | No | No |
| Family balance line | Yes | No | Yes | Yes | Hidden | Hidden |

Administration is the Vice Principal for Administration. Instruction and Student Affairs may list staff and cannot edit a staff record. A parent account may read and patch only their own guardian profile through the API. This story does not add the Parents pane to the parent role.

## Staff records

`POST /api/demo/v1/teachers/` creates a staff profile. The server allocates a unique `STF-YYYY-NNNN` code. Fields: full name, portal role (`principal`, `vice_principal_instruction`, `vice_principal_student_affairs`, `vice_principal_administration`, `registrar`, `business_manager`, `teacher`, `support_staff`), optional job title, optional school division (Early Childhood, Elementary, Junior High, Senior High), optional campus, qualifications, optional `+231` phone, optional email, employment status.

The staff backfill leaves the phone blank when the account has no phone, and clears a shared placeholder from rows it already created. The directory shows an em dash for a blank phone or email.

Homerooms and subject assignments are read from Classes & Timetable (`Classroom.homeroom_teacher` and `ClassSubjectAssignment`). The Assignments inspector tab is read-only.

Soft-deactivation sets employment to `inactive` and disables the linked login when one exists. Timetable, homeroom, and subject rows keep their teacher user FK. Reactivate restores employment and turns the login back on only when that user already has a usable password. Inactive staff stay in the directory.

`POST /teachers/<id>/send-invite/` calls the core invite service (`DOOR_DEMO`). The principal opens a direct account with `POST /teachers/<id>/account/` (`password` in the body). The principal or the Vice Principal for Administration resets a password with `POST /teachers/<id>/reset-password/` (`mode=password` or `mode=link`). Portal status is derived: `inactive`, `invited` (live `InviteToken`), `active`, or `not_invited`.

## Guardian records

`POST /api/demo/v1/parents/` creates a guardian. Relationship lives on each child link (`mother`, `father`, `guardian`, `uncle`, `aunt`, `other`), with an optional note only when relationship is `other`. Flags: `is_primary` (at most one per student; the first link becomes primary when none exists) and `is_financial_responsible` (more than one allowed). New guardians default to `sms_consent=false` and `email_consent=true`. Existing guardians keep their stored SMS consent values. The Parents inspector exposes both consent toggles; absence alerts for Daily Attendance honor them per channel.

`family_balance_lrd` is `null` until fee invoices exist. The Children tab still shows the Family balance line as `—` for principal, registrar, and business manager.

Deactivating a guardian mirrors staff: status `inactive`, login disabled, child links kept. A new child link to an inactive guardian returns `400`.

The principal or the registrar opens a parent direct account with `POST /parents/<id>/account/` (`password` and `username` in the body) and resets with `POST /parents/<id>/reset-password/` (`mode=password` or `mode=link`).

## Frontend

Both directory tables render circular `<Avatar>` thumbnails from `avatar_url` when present (falling back to initials). Opening a staff member goes to `/teachers/<id>`; a guardian to `/parents/<id>`. The inspector subtab is in `?tab=` (`profile` default omitted; `assignments` / `children` / `account`). Refresh reopens the same person and subtab.

## Backfill

Existing demo staff-role users are not directory rows until:

```bash
python manage.py backfill_demo_staff
```

That command is idempotent on `StaffProfile.user`. Division is taken from the teacher's homeroom classroom when one exists.