# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [alpha1.2] - 2026-12-18

### Added
- **Admissions Pipeline**: Added `waitlisted` and `declined` applicant stages, admissions workflow service, dashboard and global search hooks, endpoints, and tests (`eb34a59`, `cefd3ca`, `7bdec9a`, `demo/models/admissions.py`, `demo/service/admissions_service.py`, `demo/views/admissions.py`, `demo/tests/test_admissions.py`).
- **Tuition & Fees Management**: Added `FeeSchedule` model, receipt voiding fields, configurable clearance thresholds on `SchoolConfig`, PDF payment receipt template, finance service, endpoints, and tests (`2eb5156`, `798c8fd`, `7276033`, `dd36495`, `demo/models/finance.py`, `demo/models/school.py`, `demo/service/finance_service.py`, `demo/templates/demo/finance/receipt.html`, `demo/views/finance.py`, `demo/tests/test_finance.py`).
- **Library & Textbooks**: Added `LibraryLoan` and `StudyMaterial` models, catalog/loan/material management service, endpoints, and tests (`0f36e9f`, `3b83c6c`, `4a4f7e8`, `demo/models/library.py`, `demo/service/library_service.py`, `demo/views/library.py`, `demo/tests/test_library.py`).
- **School Bus Routes**: Added `BusRoute`, `BusStop`, and `StudentBusAssignment` models, route/stop/boarding log service, endpoints, and tests (`d41f11d`, `cb0ec71`, `e1122d2`, `demo/models/transport.py`, `demo/service/transport_service.py`, `demo/views/transport.py`, `demo/tests/test_transport.py`).
- **Announcements & Multi-Channel Notifications**: Added `Announcement`, `ParentInquiry`, and `SmsWallet` models, `WhatsApp` and `QUEUED`/`DELIVERED` support on `NotificationLog`, SMS/email/WhatsApp adapters, `/api/v1/webhooks/whatsapp/` webhook, Celery dispatch tasks, `publish_due_announcements` management command, and tests (`e5cfa18`, `fdf0742`, `b45bd51`, `8f1098b`, `core/models/access.py`, `core/integrations/sms_adapter.py`, `core/integrations/email_adapter.py`, `core/integrations/whatsapp_adapter.py`, `core/views/webhooks.py`, `core/urls.py`, `demo/models/communications.py`, `demo/service/communications_service.py`, `demo/management/commands/publish_due_announcements.py`, `demo/tests/test_communications.py`).
- **AI Assist**: Added AI provider adapter, `AI_RATE_LIMIT` throttling (`ai_assist`), school context aggregation service, `/api/demo/v1/` AI endpoints, and unit tests (`a13aeff`, `a8b461a`, `45fe282`, `core/integrations/ai_adapter.py`, `core/tests/test_ai_adapter.py`, `demo/service/ai_context_service.py`, `demo/views/ai.py`, `demo/tests/test_ai_assist.py`, `lib_school_management_system/settings.py`).

### Changed
- **Auth & Role Flags**: Added `is_dev` boolean to `public_user` and bypassed tenant middleware on `/api/v1/webhooks` (`d8130df`, `e5cfa18`, `core/service/auth.py`, `core/tenancy/middleware.py`).
- **Modular Demo Seeding & Service Refinements**: Split demo seeding into `demo/service/campus_ops_seed.py` and `demo/service/library_seed.py`, expanded `seed_gojo_demo` and seed tests, and refined promotion, report, settings, student, guardian, staff, and WAEC services and routes (`3af0432`, `dd36495`, `9525db7`, `d8130df`, `demo/management/commands/seed_gojo_demo.py`, `demo/views/reports.py`, `demo/views/settings.py`, `demo/urls.py`, `demo/tests/test_seed.py`).

### Documentation & Maintenance
- **README, Docs & Ignore Rules**: Added `README.md`, feature docs (`docs/admissions-pipeline.md`, `docs/tuition-and-fees.md`, `docs/library-and-textbooks.md`, `docs/school-bus-routes.md`, `docs/announcements-and-notifications.md`, `docs/ai-assist.md`), updated `docs/BACKLOG.md`, `docs/PRD.md`, `docs/SCOPE.md`, and existing feature docs, and ignored `media/` in `.gitignore` (`eb6b56b`, `f1d657b`, `f43c2f8`, `cb825ca`, `c850909`, `534dadb`, `43356a7`, `afaa366`, `d69ff49`, `823e649`).

### Upgrade & Deployment Notes
- **Database Migrations**: Run `python manage.py migrate` to apply `core/migrations/0010_notificationlog_app_scope_and_more.py` and `demo/migrations/0014` through `0018`.
- **Environment Variables**: Set `WHATSAPP_DEFAULT_TEMPLATE` and `AI_RATE_LIMIT` (defaults to `20/hour`) alongside existing `AI_*` and `WHATSAPP_*` variables documented in `.env.example`.
