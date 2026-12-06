# Tuition, Dual-Currency LRD/USD Fees, Receipts & Exam Clearance

Gojo Institute bills tuition and school fees in Liberian Dollars (LRD) with optional USD reference equivalents, supports dual-currency (LRD or USD) payment recording with immutable FX snapshots, issues sequential PDF receipts, enforces non-destructive receipt voiding, and evaluates Exam Clearance automatically or via time-bound overrides.

## Roles & Access

| Action | Principal | Business Manager | Registrar | Parent | Other roles |
|---|---|---|---|---|---|
| View Fee Schedules | Yes | Yes | Yes | Yes | No |
| Create / edit / deactivate Fee Schedules | Yes | Yes | No | No | No |
| View Student Invoices & Exam Clearance | Yes | Yes | Yes (LRD amounts masked) | Own children only | No |
| Generate batch invoices, apply discounts/waivers, or void invoices | Yes | Yes | No | No | No |
| View Payment Ledger & download Receipt PDFs | Yes | Yes | No | Own children only | No |
| Record LRD/USD payments, void receipts, or override Exam Clearance | Yes | Yes | No | No | No |

## Fee Schedules (Morning & Evening)

`GET` and `POST /api/demo/v1/fees/schedules/`, and `PATCH` and `DELETE /api/demo/v1/fees/schedules/<id>/`, manage itemized fee schedules per `(academic_year, campus, division, session)` where `session` is `morning` or `evening`. Each schedule stores:

- `tuition_lrd`
- `registration_id_lrd`
- `uniform_books_lrd`
- `waec_exam_lrd`
- `pta_activity_lrd` (exposed together with `waec_exam_lrd` as `waec_pta_lrd`)
- `lab_ict_lrd`
- `medical_lrd`
- `other_fees` (list of `{ "label", "amount_lrd" }` custom lines)

Morning and Evening schedules store independent amounts so Evening classes can be billed at lower rates. Both batch invoice generation (`POST /api/demo/v1/fees/invoices/generate-batch/`) and Admissions enrollment (`POST /api/demo/v1/admissions/<id>/enroll/`) pull itemized amounts from the active schedule matching the student's classroom session.

## Student Invoices, Discounts & Overdue Status

`GET` and `POST /api/demo/v1/fees/invoices/`, and `GET` and `PATCH /api/demo/v1/fees/invoices/<id>/`, track `total_lrd`, `discount_lrd`, `paid_lrd`, `balance_lrd`, `credit_lrd`, `payment_progress_pct`, `due_date`, and `status` (`open`, `partial`, `overdue`, `paid`, `waived`, `void`).

- Invoices with `balance_lrd > 0` and `due_date < today` are automatically marked `overdue`.
- Applying a discount (`discount_lrd > 0`) or `waived` status requires a written `discount_reason`.
- An invoice cannot be marked `void` while confirmed (unvoided) payment receipts exist on it.

## Dual-Currency Payments, Immutable FX Snapshots & PDF Receipts

`GET` and `POST /api/demo/v1/fees/payments/` record payments via `cash`, `bank_deposit` (requires `bank_name` and `reference_number`), `lonestar_mtn_momo` (requires `reference_number`), or `orange_money` (requires `reference_number`).

- **LRD payments:** settle 1:1 into `settled_amount_lrd` and store the active `fx_rate_lrd_per_usd` for reference.
- **USD payments:** convert using the active school FX rate (or an explicit positive `fx_rate_lrd_per_usd` override) and store `tendered_currency`, `tendered_amount`, `fx_rate_lrd_per_usd`, and `settled_amount_lrd` immutably so later FX rate changes never alter historical receipts.
- **Overpayment guard:** payments exceeding `balance_lrd` are rejected unless `allow_overpayment` is `true`, in which case `balance_lrd` floors at `0.00` and the excess is tracked in `credit_lrd`.
- **Receipts & PDFs:** sequential receipt numbers (`RCP-YYYY-NNNNN`) are generated automatically. `GET /api/demo/v1/fees/receipts/<id>.pdf` renders a printable WeasyPrint PDF receipt.

## Destructive Receipt Voiding

Receipts are never hard-deleted. `POST /api/demo/v1/fees/payments/<id>/void/` requires a mandatory `reason`, marks the receipt `voided` with `voided_by` and `voided_at`, recomputes `paid_lrd`, `balance_lrd`, `credit_lrd`, and invoice `status`, re-evaluates `ExamClearance` and `WaecCandidate.exam_fee_status`, and writes a high-priority `AuditEvent`.

## Exam Clearance Engine

Exam Clearance (`cleared`, `conditional`, `hold`) is automatically evaluated from the student's academic-year payment progress against `SchoolConfig` thresholds (`sem1_clearance_threshold_pct`, `sem2_clearance_threshold_pct`, and `conditional_clearance_threshold_pct`).

`POST /api/demo/v1/fees/clearance/override/` allows the Business Manager or Principal to issue a time-bound manual override (`cleared`, `conditional`, `hold`, mandatory `reason`, optional `expires_at`) or restore automatic calculation (`status: "auto"`). Expired overrides automatically revert to the computed status on read across Finance and portal report card checks (`hold_blocks_portal_report_card`).

## Local Seed

`python manage.py seed_gojo_demo` (when `DEBUG=True` and `SEED_GOJO_PASSWORD` is set) idempotently seeds Morning and Evening `FeeSchedule` rows for every campus and division (with lower Evening amounts for the same lines), `paid`/`partial`/`open` `StudentInvoice` rows, LRD and USD-tendered `CONFIRMED` receipts, one `VOIDED` receipt with audit metadata, and mixed `ExamClearance` statuses (`cleared`, `conditional` including a manual override, and `hold`).
