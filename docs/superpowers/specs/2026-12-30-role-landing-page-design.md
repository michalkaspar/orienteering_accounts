# Landing page per role

Date: 2026-12-30
Status: Approved, implemented

## Intent

Every logged-in account must land on a page it is allowed to see. Today `/` is
the account list. A member has no right to it and gets a 403 whenever they open
`/` directly (bookmark, typed address, the logo in the navbar). Members must
land on their own account ("Moje konto").

## Current state

- `/` is `AccountListView` (`orienteering_accounts/urls.py`, the include marked
  `# TODO temporary`). The same list is also at `/accounts/`.
- `LOGIN_REDIRECT_URL = '/'`. `AccountLoginView.get_success_url` already sends
  an account without `view_account` / `view_account_list` to
  `accounts:transactions`, so the login itself works. Only `/` is broken.
- `Role` has `name` and `permissions`, nothing about a landing page.
- The navbar logo links to `/`.

## Goals

- Each role has a landing page that an administrator picks in the role form.
- `/` and the login send the account to the landing page of its role.
- A member lands on Moje konto.
- Nobody lands on a 403 because of a wrongly set role.

## Non-goals

- No change to permissions or to what each page shows.
- The account list keeps its `/accounts/` address. Old links in the root form
  (`/<pk>/`, `/transactions/<uuid>/`) keep working.
- No per-account landing page.

## Approaches

1. **Field on the role (picked).** The administrator chooses the page. A role
   such as a race leader can land on Události. Costs one migration.
2. **Derived from permissions.** No new field: account list if allowed, else
   Moje konto. Smaller, but a role cannot be sent anywhere else.

Michal picked approach 1.

## Design

- `Role.landing_page`: `CharField` with choices, default `my_account`.

  | Value | Label | Target | Needs |
  |-------|-------|--------|-------|
  | `my_account` | Moje konto | same as the navbar link "Můj účet": `accounts:detail` with `view_account`, else `accounts:transactions` | nothing |
  | `accounts` | Účty | `accounts:list` | `account_view_perms` |
  | `events` | Události | `events:list` | `event_view_perms` |
  | `club_events` | Akce a přihlášky | `club_events:list` | nothing |

- `Account.get_landing_url()` returns the target of the role's landing page.
  It falls back to Moje konto when the account has no role or lacks the
  permission the target needs. A superuser without a role lands on Účty.
- New view at `/` (login required) redirects to `get_landing_url()`. It is
  placed before the root include of the account URLs, so the other root URLs
  stay.
- The `accounts/` include moves before the root include. Otherwise
  `accounts:list` reverses to `/`, which is now the redirect, and the account
  list would redirect to itself. Generated links to account pages therefore
  change from `/...` to `/accounts/...`; the old form still resolves.
- `AccountLoginView.get_success_url` uses `get_landing_url()` when there is no
  `next` parameter.
- `RoleForm` gets the `landing_page` field.
- Migration: add the field, then set `accounts` for every existing role that
  has `view_account` or `view_account_list`, so nobody lands somewhere new
  after the deploy. Other roles, "Člen" among them, keep `my_account`.

## Tests

- Member opens `/`: redirect to its transactions, not 403.
- Role with `accounts` opens `/`: redirect to the account list.
- Role set to `events` without the permission: falls back to Moje konto.
- Account without a role, and anonymous visitor (redirect to login).
- Login without `next` uses the landing page; with `next` it is honoured.
- Role form saves the landing page.

## Left to the builder

- Name and location of the redirect view.
- Wording of the field label and help text (Czech).
