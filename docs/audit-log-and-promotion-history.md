# Immutable Audit Log & Promotion History

## Overview

Every sensitive write across Gojo School (`demo`) and the platform (`core`) emits an immutable `AuditEvent` record via `core.service.audit_service.write_audit_event`.

## Immutability Guarantees

- **API**: `/api/demo/v1/audit-logs/` exposes `GET` only; `POST`, `PUT`, `PATCH`, and `DELETE` return `405 Method Not Allowed`.
- **Django ORM**: `AuditEvent.save()` rejects updates on existing rows, and `AuditEvent.delete()` / `AuditEventQuerySet.delete()` / `AuditEventQuerySet.update()` raise `ValueError` (while permitting Django's `on_delete=SET_NULL` cascade when a `User` is deleted).
- **Django Admin**: `AuditEventAdmin` is registered read-only (`has_add_permission`, `has_change_permission`, `has_delete_permission` all return `False`).

## Role-Scoped Access (`GET /api/demo/v1/audit-logs/`)

Authorized roles and their visible modules:

| Role | Visible Modules |
|---|---|
| `principal` | All `demo` modules (including `auth`, `security`, `finance`, `fees`, `gradebook`, `promotions`, `waec`, `reports`, `admissions`, `students`, `classes`, `timetable`, `attendance`, `welfare`, `conduct`, `staff`, `announcements`, `settings`, `library`, `transport`, `ai`) |
| `registrar`, `vice_principal_instruction` | `gradebook`, `promotions`, `waec`, `reports`, `admissions`, `students`, `classes`, `timetable`, `library` |
| `vice_principal_student_affairs` | `attendance`, `students`, `welfare`, `conduct`, `transport` |
| `vice_principal_administration` | `staff`, `announcements`, `settings`, `departments`, `library`, `transport` |
| `business_manager` | `finance`, `fees` |

`teacher`, `support_staff`, `parent`, and `student` receive `403 Forbidden`. The Dashboard `audit_headline` ticker uses the same role-scoped queryset.

### Query Parameters

- `actor`: Actor UUID or substring match on `actor_name` / `actor__email`
- `module`: Module name within the caller's allowed scope
- `entity_type`: Entity type filter (e.g. `PaymentReceipt`, `MarkingPeriod`, `GradeEntry`)
- `action`: Action filter (e.g. `voided`, `period_unlock`, `grade_update`, `login_failed`)
- `date_from` / `date_to`: `YYYY-MM-DD` date range
- `q`: Free-text search across actor, headline, entity type, action, and module

## Security Event Logging

- Failed sign-ins (`login_failed`) record a masked identifier (`mask_identifier`), method (`password` or `google`), failure reason, and validated client IP (`client_ip`), never storing raw passwords.
- Successful sign-ins, logouts, password changes, office password resets, invite creations/acceptances/revocations, and tenant-mismatch rejections are logged with client IP.
- Tenant database provisioning emits `tenant_provisioned` in `core`.

## Promotion Decision History & Export

- `GET /api/demo/v1/promotions/decisions/` (paginated, accessible to `principal`, `registrar`, `vice_principal_instruction`) lists `PromotionDecision` records with `recommended_outcome`, `final_outcome`, `is_overridden`, `override_reason`, and `decided_by_name`.
- `GET /api/demo/v1/promotions/decisions/export.csv` exports the filtered records as CSV.
- Exposed in the UI under **Grades & WAEC → Promotion History** and as a **Promotion Decisions** subtab inside the `36rem` frosted `AuditDrawer`.
