# Mandatory e-mail 2FA per role

Date: 2026-12-30
Status: Approved, ready for implementation planning

## Intent

A stolen registration number and password must not be enough to log in to the
IS for accounts whose role is marked as requiring a second factor. After the
password, such an account must enter a 4-digit code sent to its e-mail address.

The switch lives on the role, so the club decides which groups (e.g.
administrators, treasurer) are protected.

## Current state

- Django 3.2. Login is `AccountLoginView` (`account/views.py:112`), a plain
  Django `LoginView` with `LoginForm`; username is `registration_number`.
- `Role` (`account/models.py:85`) has `name` and `permissions`. It is edited
  through `RoleForm` and `account/role/edit.html`. `Account.role` is nullable.
- `Account.email` is nullable. `Account.email2` is a second address.
- WordPress logs members in through the IS as an OpenID Connect provider. The
  authorize endpoint redirects anonymous users to `/login/?next=...`, so it
  uses the same login page.
- E-mails are sent with `core/utils/emails.send_email` and templates in
  `templates/emails/`.
- The default cache is Redis. The password link form (`account/forms.py`)
  already keeps rate-limit counters in the cache.

## Goals

- A role has a switch "require 2FA by e-mail". Default off.
- An account whose role has the switch on gets a 4-digit code by e-mail after a
  correct password and is logged in only after entering it.
- The code goes to `Account.email` only, never to `email2`.
- The code expires.
- At most 3 wrong attempts per code; after the third the code is invalid.
- An account with such a role and no `email` cannot log in and is told to
  contact the club administrator.
- Login to WordPress through OIDC is covered by the same step.

## Non-goals

- Authenticator apps, SMS, backup codes.
- "Remember this device".
- A per-account 2FA switch or voluntary opt-in.
- Protection against someone who controls the member's mailbox. The password
  link goes to the same address, so this feature only covers stolen
  credentials.

## Anti-goals

- The account must not be authenticated in any way (session, OIDC) before the
  code is accepted.
- Codes must not be guessable by repetition: neither by retrying one code nor
  by requesting new codes without limit.

## Approaches

1. **Own intermediate step in the login flow (chosen).** After a correct
   password the view does not call `login()`. It stores a pending login in the
   session, sends the code, and redirects to a code page that logs the account
   in on success. No new dependency, one small migration, no half-logged-in
   state. Cost: attempt and rate-limit logic is written and tested here.
2. **`django-otp` / `django-two-factor-auth`.** Ready-made verification. Cost:
   new tables, the library's own wizard and templates, 6-digit default; 4
   digits, 3 attempts and per-role enforcement would be overridden anyway, and
   it adds a dependency ahead of the Django upgrade.
3. **Full login plus a middleware that blocks everything until the code is
   entered.** Small change to `LoginView`. Cost: the account is authenticated
   after the password alone, and every URL including the OIDC endpoints must
   be covered by the middleware or it is a hole.

Michal picked approach 1.

## Design

### Role

`Role` gets a boolean field (suggested name `requires_email_2fa`, default
`False`) with a migration. `RoleForm` exposes it as a checkbox.

### Login flow

1. `/login/`: registration number and password, as today.
2. Password correct and the account's role does not require 2FA (or the
   account has no role): log in as today.
3. Password correct, role requires 2FA, `email` empty: do not log in. Show an
   error on the login page telling the member to contact the club
   administrator.
4. Password correct, role requires 2FA, `email` set: do not log in. Create a
   code, send it, remember the pending login in the session (account, auth
   backend, `next` URL), redirect to `/login/code/`.
5. `/login/code/`: a single field for the code and a "send again" button.
   - Correct code: log the account in, drop the pending login and the code,
     redirect exactly where `AccountLoginView` would have (`next` first, so
     the OIDC authorize request continues).
   - Wrong code: count the attempt. After the third wrong attempt the code is
     deleted and the member is sent back to `/login/` with a message; a new
     code requires the password again.
   - Expired or missing code / no pending login: back to `/login/`.

### Code rules

- 4 digits, `0000`–`9999`, generated with `secrets`.
- Valid 10 minutes.
- 3 wrong attempts invalidate it.
- A code works once.
- At most 5 codes per account per hour, counting both new logins and "send
  again". Over the limit: no code is sent, the member sees "too many attempts,
  try later".
- Requesting a new code invalidates the previous one.

With these limits an attacker who has the password gets at most 15 guesses out
of 10 000 per hour.

### E-mail

New template `templates/emails/login_code.html` extending `emails/base.html`,
sent through `send_email` to `[account.email]`. It contains the code, its
validity, and a line saying that if the member is not logging in right now,
someone knows their password and they should change it.

If sending fails, the member is not logged in and sees an error.

## Decisions made by Claude (not discussed in detail)

- 10 minute validity, 5 codes per hour, "send again" button: proposed in the
  conversation, not objected to.
- The code and its attempt counter live in the Redis cache with a TTL, not in
  the database. Reason: expiry is free and the project already uses the cache
  for login-related counters.
- The code page shows the address in masked form (`j***@seznam.cz`) so the
  member knows which mailbox to check.
- Turning the switch on does not log out existing sessions of that role. The
  code is required from the next login.
- The role edit page warns when the role has active accounts without an
  e-mail, because those accounts will be locked out. This also protects an
  administrator from locking themselves out.
- The 5-per-hour limit lets someone who knows the password block the real
  member's login for up to an hour. Accepted: that person already has the
  password, and the member is alerted by the code e-mails.

## Left to the builder

- Names of the view, form, URL, cache keys and session keys.
- Whether the cached code is stored hashed.
- Constants for validity and limits in settings.
- Wording of the Czech texts, in the tone of the existing login pages.
- A changelog entry in `core/changelog_data.py`.
- Tests: role switch off/on, missing e-mail, correct code, wrong code three
  times, expired code, reuse of a code, resend, hourly limit, `next` kept for
  OIDC, `email2` never receives the code, no session authentication before the
  code is accepted.
