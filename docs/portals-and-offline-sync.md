# Guardian and student portals, mobile money, and offline synchronization

Gojo Institute provides dedicated consumer-facing portal views for parents and students, interactive Liberian mobile money collections, and offline resilience with conflict resolution.

## Guardian and student portals

### Guardian portal

Authenticated parents and guardians access a dedicated standalone portal shell (`/portal/parent`) scoped strictly to their linked children:

- **Child switcher**: Guardians with multiple enrolled children can switch between active profiles with immediate updates across all portal tabs.
- **Overview**: Summarizes attendance rate, latest academic standing and class rank, outstanding LRD/USD tuition balance, exam clearance status, WAEC readiness (for Grade 9 / Grade 12 candidates), bus route assignment, active library loans, and recent conduct notes.
- **Attendance**: Displays daily roll-call records (`Present`, `Late`, `Absent`, `Excused`) with status filtering and summary counts.
- **Academic evaluations & Report Card PDF**: Displays 6-period evaluation scores, semester examination averages, class rank, WAEC readiness details, and a downloadable PDF Report Card with scope selection (`Annual`, `Semester 1`, `Semester 2`, `Marking Period`). When the school setting `hold_blocks_portal_report_card` is enabled and a child's exam clearance is `Hold`, on-screen grades remain visible while PDF report card downloads are withheld with a Business Manager clearance hold notice (`403 clearance_hold`).
- **Tuition ledger & receipts**: Itemizes billed tuition against verified payments received in LRD (with optional USD equivalent toggle), displays exam clearance status, and provides downloadable PDF payment receipts (`/api/demo/v1/fees/receipts/<id>.pdf`).
- **Timetable, Bus Route & Library**: Shows the child's weekly 6-period classroom schedule, assigned school bus route and ordered stop times, checked-out library book loans, and grade/department-matched PDF study materials.
- **Notices & SMS/Email consent**: Shows published school announcements and lets guardians toggle SMS/WhatsApp and Email consent preferences (`PATCH /api/demo/v1/portal/parent/preferences/`).
- **Parent inquiries & staff triage**: Guardians can submit and track inquiries (`Academic`, `Fees & Clearance`, `Welfare`, `Transport`, `General`) linked to a specific child or general family matters. Incoming inquiries surface in the staff `Parent Inquiries` triage subtab under Announcements (with live unread count synced to the sidebar Announcements badge) where Principal, Registrar, Vice Principals, Business Manager, and assigned teachers can update status (`Open`, `In Review`, `Resolved`) and post replies.
- **Strict isolation**: All `/api/demo/v1/portal/parent/*`, report card, receipt, and inquiry endpoints enforce guardian-child ownership server-side, returning `403 Forbidden` and recording a `portal_access_denied` audit event on cross-family access attempts.

### Student portal

Authenticated students access a read-only portal:
- A 6-period weekly schedule for their morning or evening session with subject titles, room assignments, and instructor names.
- Term progress reports and grade averages.
- Issued library book loans with barcodes, checkout dates, and due dates.
- Transportation assignment details including assigned route number and pickup stop times.

## Liberian mobile money collections

The tuition workflow supports direct collections through Lonestar Cell MTN Mobile Money and Orange Money Liberia.

- **Carrier selection**: Operators or guardians specify either Lonestar MTN MoMo (USSD service code `*156#`) or Orange Money Liberia (USSD service code `*144#`).
- **Collection prompt**: Dispatches an interactive USSD push prompt to the subscriber's Liberian mobile number (`+231`).
- **Settlement and receipts**: Upon subscriber PIN confirmation, the system confirms payment, updates the invoice balance, generates a unique numbered payment receipt, and grants the student semester examination clearance.

## Admissions conversion wizard

Accepted applicants in the admissions pipeline transition into enrolled students through a guided enrollment workflow:
- Verifies entrance exam scores and applicant profile.
- Assigns an official student identification number (`GI-YYYY-NNNN` format), campus, division, and homeroom section.
- Links guardian account contacts and binds the student to the active grade-level fee schedule.
- Immediately reflects the student across directory searches, grade registers, and enrollment counters.

## Progressive web app offline mode and synchronization

For campuses operating with intermittent power and internet connectivity, client state is preserved through Service Worker asset caching and IndexedDB data storage.

- **Status indicator**: The top navigation bar displays real-time connectivity status (online, offline with pending mutation count, or synchronization conflict).
- **Offline outbox queue**: Create, update, and delete actions performed while offline (such as marking homeroom attendance or recording conduct notes) are saved locally and queued with an idempotency key.
- **Synchronization**: Once network connectivity is restored, queued mutations drain in first-in, first-out sequence.
- **Conflict resolution**: When concurrent mutations trigger a version conflict, the interface presents a side-by-side comparison between the local mutation and the remote server state, allowing the operator to keep the local change, accept the server value, or record a manual merge.
