# Authentication

Gojo, the platform, and each core school keep separate accounts. The same email may exist once in each of those buckets. Email and phone are optional. A phone, when set, is stored as a Liberian `+231` number with nine national digits. An account without an email must have a `login_alias` the person types at sign-in.

Sign-in accepts an email, a Liberian phone, a student ID (`GI-YYYY-NNNN`), a staff ID (`STF-YYYY-NNNN`), or a parent username. Matching order is email (when the value contains `@`), then Liberian phone, then `login_alias`. `0770123456`, `770123456`, `231770123456`, and `+231770123456` are the same number. A wrong password, an inactive account, and an account in a different bucket all return the same `401` response.

There is no public registration endpoint. The office opens a direct account with a first password, or sends an email invite when an address is present.

## Tokens

`POST` login returns a bearer access token that lasts 15 minutes. The token carries `app_scope` (`demo` or `core`), `tenant_slug` (empty for Gojo and for a platform admin), and `role` (empty until memberships exist). A Gojo token is rejected on `/api/v1/`. A core token is rejected on `/api/demo/v1/`. A school token is rejected for any other school.

The refresh token is an `HttpOnly` cookie with `SameSite` controlled by `COOKIE_SAMESITE` (`Lax` by default; `Strict` or `None` are also accepted). It is `Secure` when `DEBUG` is false, lasts 7 days, and is stored only as a SHA-256 hash. Cookie names are `refresh_demo`, `refresh_<school-slug>`, and `refresh_platform`. Each cookie is limited to that API's auth prefix and is not shared across hosts. For cross-origin HTTPS deployments where the frontend and backend sit on different sites (such as a Render Static Site talking to a Render Web Service), set `COOKIE_SAMESITE=None` and include the frontend origin in `CORS_ALLOWED_ORIGINS`. `SECURE_PROXY_SSL_HEADER` honors `X-Forwarded-Proto: https` behind a TLS-terminating proxy.

Refreshing a cookie revokes that cookie and sets a new one. Other schools, Gojo, and platform stay signed in. Logging out revokes only that browser session. Presenting a cookie that was already rotated revokes every refresh token for that one account.

`GET /auth/sessions/` lists the valid refresh cookies the browser sent. It returns the account kind, user id, email, tenant slug, and `issued_at`. It does not return tokens and it does not rotate cookies. An empty list is `200`.

## Doors

Gojo uses `/api/demo/v1/auth/` for `login/`, `google/`, `refresh/`, `logout/`, `me/`, `password/`, `config/`, `sessions/`, and staff account password resets under `accounts/<user_id>/reset-password/`. The tenant header is ignored. A bad or expired bearer on `config/`, `login/`, `google/`, `refresh/`, `logout/`, and `sessions/` is ignored. A valid core token on any Gojo path is still rejected. `GET /auth/me/` still requires a valid Gojo token and returns `password_change_required` and `login_alias`.

A core school uses the same paths under `/api/v1/auth/`. Login, Google, refresh, and logout require an active school: `X-Tenant-Slug` when routing is `header_path`, or the school host when routing is `subdomain`. A missing header is `400`. An unknown host is `404`. A suspended school is `403`.

Platform sign-in uses `/api/v1/auth/platform/login/`, `google/`, `refresh/`, and `logout/`. These reject a school slug header. On a subdomain deployment the host is `platform.<base-domain>`.

Login and Google, refresh, and logout require the CSRF token from `GET /auth/config/` in the `X-CSRFToken` header, along with the CSRF cookie. Login and Google are limited to 5 requests per minute per IP.

`GET /auth/me/` reads the bearer token. A school header, when sent, must match the token. In subdomain mode the host must be that school's host. A platform profile is served only on `platform.<base-domain>`.

## Google sign-in

`POST .../auth/google/` accepts `{ "id_token" }`. The backend checks the token signature, issuer, audience (`GOOGLE_OAUTH_CLIENT_ID`), expiry, and `email_verified`. The email must already belong to an active account in that bucket. Google sign-in does not create accounts.

If `GOOGLE_OAUTH_CLIENT_ID` or `GOOGLE_OAUTH_CLIENT_SECRET` is blank, the endpoint returns `503` and does not call Google. `GET /auth/config/` reports `google_enabled` and does not include either secret.

## Privacy notice

`GET /auth/config/` returns `hosting_region`, `data_controller_name`, and a `privacy_notice` object. When either setting is blank, `privacy_notice.configured` is false and `warning` says the notice is not configured. The notice also states that guardians can opt in or out of SMS. On `/api/demo/v1/auth/config/`, the body also includes `school_name` for the sign-in card and shell brand.

## Roles

An account can hold more than one role. A permission check passes when any of those roles allows the action. The access token still carries one `role` string, the highest of `platform_super_admin`, `principal`, `vice_principal_instruction`, `vice_principal_student_affairs`, `vice_principal_administration`, `registrar`, `business_manager`, `teacher`, `support_staff`, `parent`, and `student`. An account with no role sends an empty string. `platform_super_admin` belongs only on a platform account.

`GET` and writes on divisions and subjects allow the principal, registrar, business manager, and teacher to read. Only the principal and registrar may write. Everyone else, including a token with no role, receives `403`.

## Invites and direct accounts

There is no public registration route. A principal or platform super admin may invite any school role. A registrar may invite a parent or a student only. The registrar cannot invite staff and cannot open a staff login. Only a platform super admin may grant `platform_super_admin`, from `/api/v1/auth/platform/invites/`.

`POST .../auth/invites/` requires `email`, `role`, and `display_name`. Phone is optional. The invite does not take a campus. A new person is created inactive, and the email contains a single-use token that expires in 72 hours. The response reports `delivery` and never includes the token. A live unused invite blocks another invite. An expired invite does not. An active account that lacks the role receives it immediately and no token is sent. An active account that already has the role returns `400`.

The office can also open a direct account from a staff, student, or parent profile, with a first password. That sets `password_change_required`. Staff and students use one path: an invite hides Set password, and a password hides Send invite. Parents may have both an invite and an office password. Whenever the office sets a parent password, the office also sets a username. Accepting a parent invite replaces the office password, clears `password_change_required`, and saves the username chosen on that screen.

`POST .../auth/invites/<id>/revoke/` removes a live invite. The pending role is removed. If that person never activated and has no roles left, the account is deleted.

`POST .../auth/invites/accept/` takes the token and either a password or a Google `id_token`. A parent accept also takes `username`. Sending both password and Google, or neither, returns `400`. The Google email must match the invited account. Accept marks the account active, clears `password_change_required`, revokes earlier sessions, and starts a session. A used or expired token with no matching `Idempotency-Key` returns `400` and "This invite is invalid." The same key and body checks the password or Google token again and starts a new session. The access token is not stored. A failed check returns `400`, `invite_used`, and "This invite was already used. Sign in." A different body with that key returns `409`.

When SMTP is configured, invites are sent through SMTP. When `DEBUG` is true, the same message is also printed to the console for local testing. When `DEBUG` is false and the SMTP settings are incomplete, the invite is still stored, `delivery` is `UNCONFIGURED`, and nothing is sent.

## Password reset and forced change

`POST .../auth/password-reset/request/` always returns the same sentence. An active account matched by email or by phone receives one token. The token is emailed to the address on the account when one exists. When the login matched a phone, the same message is also requested by SMS; a missing gateway records `UNCONFIGURED` and does not stop the email. A student ID, staff ID, or parent username does not send a reset message. The token expires in one hour. An unknown or inactive login receives nothing. The same `Idempotency-Key` and body does not send a second message.

`POST .../auth/password-reset/confirm/` sets the new password, clears `password_change_required`, and revokes every refresh token for that account. It does not start a session. A used or expired token returns `400`.

Staff may also reset a password after a role check. The principal may reset anyone in the school. The registrar may reset students and parents. The Vice Principal for Administration may reset teachers and support staff. Instruction and Student Affairs cannot reset passwords. Only the principal may reset a principal, a vice principal, the registrar, or the business manager. Staff reset can send the link (`mode=link`) when email or phone exists, or set a temporary password (`mode=password`) in every case. A temporary password sets `password_change_required` and revokes sessions. It revokes unused reset links. It does not revoke a live parent invite.

`POST .../auth/password/` takes `current_password` and `new_password` for the signed-in user, clears `password_change_required`, and keeps this browser's refresh cookie. The client shows a change-password screen before the app shell while the flag is set. School APIs still accept the access token during that time.

Request, confirm, and invite accept are limited to 5 requests per minute per IP and use the same CSRF check as login.

## Sessions

`GET /auth/sessions/` lists the valid refresh cookies the browser sent. Each row includes `session_id` and `issued_at`. `DELETE /auth/sessions/<session_id>/` revokes that one cookie. Other devices stay signed in. Password reset still revokes every device.

## Idempotency

`Idempotency-Key` is honored on invite creation, invite revoke, invite accept, password-reset request, password-reset confirm, and division and subject updates. The same key and body returns the stored response for 7 days and does not write another row. Invite accept stores only an accepted marker and starts a new session on replay. The same key with a different body returns `409` and `idempotency_conflict`. Login, refresh, logout, and Google sign-in ignore the key.

`If-Unmatched-Since` on a division or subject update returns `409` and `SYNC_CONFLICT` with `server_record` when the stored `updated_at` is newer. An equal timestamp is not a conflict.

## Local seed

`python manage.py seed_gojo_demo` creates Gojo staff accounts when `DEBUG` is true and `SEED_GOJO_PASSWORD` is set:

- `satoru.gojo@gojo.test`, Satoru Gojo, principal
- `beatrice.toe@gojo.test`, Beatrice Toe, registrar
- `joseph.freeman@gojo.test`, Joseph Freeman, business manager
- `demiz.kweh@gojo.test`, Demiz Kweh, vice principal for instruction
- `roberts.kumeh@gojo.test`, Roberts Kumeh, vice principal for student affairs
- `wallace.dolo@gojo.test`, Wallace Dolo, vice principal for administration
- `grace.johnson@gojo.test`, Grace Johnson, teacher

Running it again does not duplicate rows, and it does not change an existing password or display name. The same command also creates the campus student and teacher logins described in School settings, plus two ID sign-in accounts: student `Satta Kamara` (`GI-<year>-0000`, no email) and parent `Korto Flomo` (`korto.flomo`, no email and no phone). Both receive `password_change_required` only when first created. The password stays in `.env`.

## Browser client

The Gojo Institute client calls `/api/demo/v1/` (prefixed by `VITE_API_ORIGIN` when set, or relative in local dev through the Vite proxy) and sends credentials on every request. The access token stays in memory. `GET /auth/config/` supplies `csrf_token`, which the client copies into `X-CSRFToken` on unsafe auth requests. A `401` on a signed-in request refreshes `refresh_demo` once and retries. Login, Google sign-in, refresh, and logout do not send `Idempotency-Key`. Invite acceptance, password-reset request, and password-reset confirmation do. The client keeps one key while the submitted fields stay the same and uses a new key when those fields change.

Public sign-in uses the template two-column layout. `GET /auth/config/` supplies `school_name` for the header and credential card. The right card switches in place among Sign In, Forgot Password, and Accept Invite. The sign-in identifier field shows a `+231` prefix only when the value looks like a Liberian mobile number (digits with optional leading `0` or `231`, no `@`, and not a `GI-` or `STF-` id). Password fields support Show/Hide. Forgot password keeps the existing reset-request API and success sentence. Accept invite always offers an optional parent username field; the backend applies it only for parent invites.

After login, `PublicUser` includes `login_alias` and `password_change_required`. While `password_change_required` is true, the client shows a dedicated change-password screen and calls `POST /api/demo/v1/auth/password/` with `current_password` and `new_password` before any workspace route. That screen offers Sign out but not password generation.

Staff, student, and parent inspectors include an Account tab. The office can set a first password (Generate and Copy), reset with mode `password` or `link`, and send invites where policy allows. Staff and students hide Set password when an invite is pending and hide Send invite when a portal password is already active. Parents may show both invite and set-password actions; invite stays disabled without an email. Parent set-password requires a username; the client suggests one from the guardian name.

Each workspace pane has its own address: `/dashboard`, `/students`, `/admissions`, `/fees`, `/classes`, `/attendance`, `/grades`, `/teachers`, `/parents`, `/library`, `/transport`, `/announcements`, and `/settings`. A refresh reopens that address. Public screens are `/login`, `/invite`, `/forgot-password`, `/reset-password`, and `/privacy`. Invite and reset screens read `?token=` and also accept a pasted token.

When `GOJO_APP_ORIGIN` is set, demo invite and reset emails add a second line with that origin and `/invite?token=` or `/reset-password?token=`. A blank origin omits the link. The token sentence stays in the message. Dates and times in the client use `Africa/Monrovia`. The topbar `LRD` / `+ USD` choice is stored in this browser.

