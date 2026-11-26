# Principal Dashboard & Global Search

Gojo Institute’s Principal Dashboard and topbar Global Search read live rows from `/api/demo/v1/`. Wired screens never fall back to frontend fixture numbers.

## API

- `GET /api/demo/v1/dashboard/` — role-scoped KPIs, combo chart series (`sem1`, `all`, `waec`), cashflow (`week`, `month`, `term`), alerts, catchment, watchlist, and the latest audit headline. Teacher and support staff do not receive tuition or cashflow blocks.
- `GET /api/demo/v1/search/?q=` — students, guardians, classes, staff, receipts, and library books. Teachers do not see receipts or other classes’ students. Receipt hits open `/fees`, books `/library`, applicants `/admissions` (those panes may still be unwired).

Domain models used by these reads: `StudentInvoice`, `PaymentReceipt`, `ExamClearance`, `AdmissionApplicant`, `LibraryBook`, `WaecCandidate`, and `core.AuditEvent`. Fees, Admissions, Library, and Grades tracker panes, receipt voids, and the audit drawer stay later.

## Directory address

Students keep `q`, `campus`, `division`, `grade`, `section`, `status`, `catchment`, and `page` in the URL. Teachers keep `q`, `campus`, `division`, and `page`. Parents keep `q` and `page`. A refresh restores them. Catchment bars on the dashboard navigate to `/students?catchment=…`.

Right-click on a student, staff, or guardian row offers Open Inspector and Copy Record ID. Log Quick Note is student-only and saves a homeroom conduct note. A linked child in the guardian inspector opens that student’s inspector.

## Seed

`python manage.py seed_gojo_demo` (DEBUG + `SEED_GOJO_PASSWORD`) ends with `seed_dashboard_domain()`:

- Greater Monrovia catchment zones on active students
- One locked attendance session per campus for Africa/Monrovia today
- At least one uncovered bell slot for today
- One current-year invoice per active student (paid / partial / unpaid mix), matching receipts and exam clearance
- A `WaecCandidate` row for every active Grade 9 and Grade 12 student
- A small set of applicants, library books, and audit headlines

Re-running the command is idempotent and refreshes today’s attendance and uncovered slot when the calendar day rolls.
