# Fail-Closed Gojo AI Assist

## Overview

Gojo School (`demo`) provides a role-scoped, privacy-minimized AI assistant named **Gojo** backed by a provider-agnostic, fail-closed LLM adapter in `core/integrations/ai_adapter.py`. Staff can query Gojo from the Principal Dashboard quick query bar, the icon-only Topbar Gojo button, or the icon-only Gojo buttons on operational panes (`students`, `admissions`, `fees`, `classes`, `attendance`, `grades`, `teachers`, `parents`, `library`, `transport`, `announcements`).

## Provider Adapter (`core/integrations/ai_adapter.py`)

The adapter supports three LLM providers selected via environment variables:

- `AI_PROVIDER`: `gemini`, `openai`, or `anthropic` (accepts aliases `google`/`google_gemini` and `claude`).
- `AI_API_KEY`: provider API key.
- `AI_MODEL`: model identifier for the configured provider.
- `AI_RATE_LIMIT`: per-user request rate limit for `POST /api/demo/v1/ai/assist/` (defaults to `20/hour`).

### Fail-Closed Behavior

- `ai_configured()` returns `True` only when `AI_PROVIDER` is supported and `AI_API_KEY` and `AI_MODEL` are both non-empty.
- When any required setting is absent, `generate_completion()` raises `AiNotConfiguredError` and `POST /api/demo/v1/ai/assist/` returns `503 Service Unavailable` (`code: "ai_not_configured"`). No hardcoded or simulated AI answers are ever returned.
- Upstream HTTP or network failures raise `AiProviderError` and return `502 Bad Gateway` without exposing raw API keys. For Gemini, `x-goog-api-key` is sent as an HTTP header and never placed in the URL.

## Role Scoping & Privacy Guardrails (`demo/service/ai_context_service.py`)

### Allowed Roles & Domain Boundaries

Only staff roles granted `ai` access may call `/api/demo/v1/ai/assist/` (`parent`, `student`, and `support_staff` receive `403 Forbidden`):

- **Principal & School-Wide Roles**: enrollment, school leadership directory (Principal, Vice Principals, Registrar, Business Manager), current user, campuses, divisions, staff counts, today's attendance, uncovered bell slots, at-risk academic/attendance summary, WAEC readiness, admissions pipeline summary, library catalog & overdue loans, bus route capacity & riders, announcements & open inquiries, SMS wallet balance (for authorized roles), and tuition/overdue/exam-hold finance totals (for finance roles).
- **Business Manager**: enrollment, WAEC fee status, open admissions, and tuition/overdue/exam-hold finance totals. Academic/attendance summaries (`at_risk_summary`) are excluded (`403`).
- **Registrar**: enrollment, today's attendance, uncovered bell slots, at-risk summary, WAEC readiness, and open admissions (no finance totals).
- **Vice Principal for Instruction & Vice Principal for Student Affairs**: enrollment, today's attendance, uncovered bell slots, at-risk summary, and WAEC readiness (no finance totals or admissions).
- **Teacher**: strictly scoped to their own assigned classrooms via `students_for_actor` and `classrooms_for_actor` — never school-wide totals, finance balances, or admissions.

### PII Minimization

- Student-level items (students below `SchoolConfig.pass_threshold`, high absenteeism `>= 3` absent days in locked sessions, or WAEC gaps) are represented solely by `student_code`, classroom/grade label, and numeric metrics.
- Student names, guardian names, phone numbers, email addresses, street addresses, and credentials are never included in prompts sent to external LLM providers.

## API Endpoints (`/api/demo/v1/ai/assist/`)

- `GET /api/demo/v1/ai/assist/`: returns `{assistant_name, configured, provider, model, scope_role, allowed_actions}` for all AI-eligible roles (including Teachers and Vice Principals) so the UI can display an upfront configuration notice without requiring admin settings permissions.
- `POST /api/demo/v1/ai/assist/`:
  - Accepts `{action_type, prompt?, pane?, history?, sms_mode?}`.
  - Supported `action_type` values: `daily_briefing`, `draft_parent_notice`, `at_risk_summary`, `custom_query`.
  - Input bounds: `prompt` max `1000` characters; `history` max `6` messages (3 prior follow-up turns), max `2000` characters per message.
  - Throttled per authenticated user via `AiUserRateThrottle` (`ai_assist` scope).
  - Returns `{action_type, answer, provider, model, tokens_used, input_tokens, output_tokens, latency_ms, scope_role, char_count, sms_segments}`.

## Audit Logging

Every `POST /api/demo/v1/ai/assist/` request records an immutable `AuditEvent` (`app_scope="demo"`, `module="ai"`, `entity_type="ai_assist"`, `action=action_type`) with `actor`, `role`, and metadata-only `after_json` (`action_type`, `provider`, `model`, `tokens_used`, `input_tokens`, `output_tokens`, `latency_ms`, `scope_role`, `turn_count`, `status`). Raw prompt and response text are never stored in `AuditEvent`.

## Frontend Surfaces (`gojo-school-mgt-sys`)

- **Topbar & Pane Gojo Buttons (`GojoAiButton.tsx`, `Topbar.tsx`)**: icon-only Gojo triggers in the Topbar and across operational panes open `AiAssistModal` pre-seeded with the active `pane` and contextual quick prompts.
- **Gojo Modal (`AiAssistModal.tsx`)**: supports role-filtered actions, pane-contextual suggestions, in-memory multi-turn follow-ups (up to 3 follow-up turns, reset on close or action switch), an SMS-concise mode with live `160/153`-character segment counting, clipboard copy, and an `Open in Announcements` handoff for Principal and Registrar.
- **Dashboard Gojo Query Bar (`DashboardScreen.tsx`)**: single-shot query input and `Briefing` shortcut inside the Campus Tasks & MoE Alerts card with a `Continue in Modal` handoff and a non-crashing `Gojo is not configured` banner when `503` is returned.
