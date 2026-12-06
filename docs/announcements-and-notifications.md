# Announcements, Multi-Channel Notifications & SMS Wallet

## Overview

Gojo School (`demo`) provides an announcements broadcast workflow, role-routed parent inquiry triage, and an LRD-denominated School SMS Wallet backed by fail-closed messaging adapters in `core/integrations/`.

## Multi-Channel Adapters (`core/integrations/`)

All notification attempts are recorded in `core.models.NotificationLog` with `channel` (`email`, `sms`, `whatsapp`), `status` (`QUEUED`, `SENT`, `DELIVERED`, `FAILED`, `UNCONFIGURED`), `provider`, `provider_message_id`, `error_message`, `app_scope`, `reference_type`, and `reference_id`. Message bodies are never stored in `NotificationLog`.

- **Email (`email_adapter.py`)**: Uses Django SMTP configuration (`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`). When `DEBUG=False` and SMTP is unconfigured, delivery fails closed as `UNCONFIGURED`.
- **SMS (`sms_adapter.py`)**: Supports `arkesel`, `africas_talking`, and `twilio`.
  - Requires `SMS_PROVIDER`, `SMS_API_KEY`, and `SMS_SENDER_ID` (plus `SMS_USERNAME` for Africa's Talking or `SMS_ACCOUNT_SID` for Twilio).
  - `SMS_SENDER_ID` has a blank fallback (`""`) and is never hardcoded; if blank, `sms_configured()` returns `False` and sends fail closed as `UNCONFIGURED`.
  - Arkesel v2 automatically sets `"sandbox": true` when `DEBUG=True`.
  - SMS segments are counted as 1 unit for up to 160 characters, or `ceil(length / 153)` units when longer.
- **WhatsApp Business Cloud API (`whatsapp_adapter.py`)**: Uses `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_VERIFY_TOKEN`, and optional `WHATSAPP_DEFAULT_TEMPLATE` (defaults to `school_announcement`). Fails closed as `UNCONFIGURED` when credentials are absent.
- **WhatsApp Webhook (`/api/v1/webhooks/whatsapp/`)**:
  - `GET`: Verifies `hub.mode=subscribe` and `hub.verify_token` against `WHATSAPP_VERIFY_TOKEN`, echoing `hub.challenge`.
  - `POST`: Updates `NotificationLog.status` (`SENT`, `DELIVERED`, `FAILED`) matched by `provider_message_id`.
- **Phone Password Reset**: When a password reset is requested for an account with a phone number, the reset link email is always dispatched and an SMS is also sent when the SMS gateway is configured. Missing SMS credentials never block the email.

## Announcements & SMS Wallet (`demo`)

### Models (`demo/models/communications.py`)
- `Announcement`: `title`, `body`, `audience_type` (`all_campus`, `parents_only`, `teachers_only`, `students_only`, `campus`, `division`, `grade`, `waec_candidates`), target FKs, `channels` (`IN_APP`, `EMAIL`, `SMS`, `WHATSAPP`), `whatsapp_template_name`, `status` (`DRAFT`, `SCHEDULED`, `PUBLISHED`, `ARCHIVED`), `scheduled_for`, `published_at`, and SMS estimate/actual counters.
- `SmsWallet`: Singleton school SMS credit balance in LRD (`balance_lrd`, `unit_cost_lrd` defaulting to `15.00`, `sender_id` synced from `SMS_SENDER_ID`, `allow_platform_credit_override`).
- `SmsWalletTransaction`: Immutable ledger (`TOPUP`, `DISPATCH_DEBIT`, `REFUND`) with `balance_after_lrd`, `payment_method`, `reference`, and `announcement`.
- `ParentInquiry` & `ParentInquiryReply`: Parent-to-school inquiry threads with category routing, staff unread tracking, status triage (`OPEN`, `IN_PROGRESS`, `RESOLVED`, `CLOSED`), and email notifications on staff replies.

### Fail-Closed & Atomic Billing Rules
- **Unconfigured SMS on Publish**: If `SMS` is the only deliverable channel and SMS credentials are missing, publishing logs `UNCONFIGURED` in `NotificationLog`, keeps the notice in `DRAFT`, leaves `SmsWallet` untouched, and returns `503`. If `IN_APP` or `EMAIL` is also selected, the notice publishes (`200`), delivers configured channels, logs `UNCONFIGURED` for SMS, and never debits `SmsWallet`.
- **Insufficient Balance**: Publishing an SMS notice when `SmsWallet.balance_lrd` is below the estimated segment cost (and `allow_platform_credit_override` is false) returns `400` before dispatching.
- **Reserve & Auto-Refund**: Publishing locks `SmsWallet`, debits the estimated cost (`DISPATCH_DEBIT`), and Celery task `dispatch_announcement_notifications` automatically posts a `REFUND` transaction for any unsent or failed SMS recipients.
- **Guardian Consent**: Guardians with `sms_consent=False` are excluded from SMS and WhatsApp dispatch.

### Endpoints (`/api/demo/v1/`)
- `GET/POST /api/demo/v1/announcements/`
- `GET/PATCH/DELETE /api/demo/v1/announcements/<uuid:announcement_id>/`
- `POST /api/demo/v1/announcements/<uuid:announcement_id>/publish/`
- `POST /api/demo/v1/announcements/<uuid:announcement_id>/archive/`
- `GET/PATCH /api/demo/v1/sms-wallet/`
- `POST /api/demo/v1/sms-wallet/topup/`
- `GET /api/demo/v1/notifications/logs/`
- `GET/POST /api/demo/v1/inquiries/`
- `GET/PATCH /api/demo/v1/inquiries/<uuid:inquiry_id>/`
- `POST /api/demo/v1/inquiries/<uuid:inquiry_id>/replies/`

## Local Seed

`python manage.py seed_gojo_demo` (when `DEBUG=True` and `SEED_GOJO_PASSWORD` is set) idempotently seeds `PUBLISHED`, `DRAFT`, and `SCHEDULED` `Announcement` records without sending live SMS (`actual_sms_sent = 0`), initializes the `SmsWallet` with an opening `TOPUP` ledger transaction, and seeds sample `ParentInquiry` threads. AI Assist credentials are never seeded.
