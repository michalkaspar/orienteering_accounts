# IS as OpenID Connect provider for the club WordPress site

Date: 2026-12-30
Status: Approved, ready for implementation planning

## Intent

The club has a new WordPress website. Members must log in there with their IS
identity, and WordPress must know each member's IS role so it can grant
different rights (e.g. coach or board member versus ordinary member).

The IS (this Django project) becomes the identity provider. WordPress is an
OpenID Connect client. All club members log in, not only the handful of
administrators who use the IS today, so members also need a way to set their
own password.

## Current state

- Django 3.2, Python 3.9. `Account` is `AUTH_USER_MODEL`; login is
  `registration_number` + password at `/login/` (`AccountLoginView`,
  `LoginForm`).
- No OAuth, OIDC, or REST API exists.
- Passwords can only be set by an administrator
  (`AccountPasswordSetView`, `accounts/<pk>/password-change/`). There is no
  password reset by e-mail. Most members have no password.
- `Account.email` is nullable. Several accounts can share one e-mail address
  (children using a parent's address).
- Each account has one role (`Account.role`, FK to `Role`; the default role is
  named "Člen"). `Role.name` is free text edited in the IS.
- `Account.objects` returns only `is_active=True` accounts, so inactive members
  already cannot log in.
- An older integration exists: `AccountTransactionsEmbeddedView` accepts an
  HS256 JWT signed with a shared secret. It is unrelated to this work.
- The Django admin is not usable: `Account` has no `is_staff` and there is no
  `admin.py`.
- `AccountPasswordSetView` (`account/views.py:160`) declares
  `permissions_required` but does not inherit `PermissionsRequiredMixin`, so
  any logged-in account can set any other account's password. Harmless while
  only administrators have passwords; a takeover path once every member does.
- `LazyPermission` (`account/models.py:38`) raises `AttributeError` for an
  account with `role=None`.
- Existing IS mail goes to both `email` and `email2`
  (`Account.email_recipients`).
- E-mail is sent through SMTP (`smtp-relay.gmail.com`), templates live in
  `orienteering_accounts/templates/emails`.

## Goals

1. WordPress can log a member in through the standard OIDC authorization code
   flow against the IS.
2. The ID token and userinfo response carry the member's identity and IS role.
3. Any active member with an e-mail address on their account can set a
   password for the first time, and reset it later, without an administrator.
4. Giving every member a password does not give them access to anything in the
   IS they should not reach.

## Non-goals

- Changing how the existing embedded-transactions JWT integration works.
- A general REST API for IS data (balances, entries). Only identity and role
  are exposed.
- Multi-factor authentication, social login, Google Workspace login.
- Building or theming the WordPress site. Only the plugin configuration is
  documented.
- Single logout across IS and WordPress (see "Left to the builder").
- Upgrading Django.

## Anti-goals

- An inactive member, or someone who left the club, being able to log in to
  WordPress.
- The password e-mail flow revealing whether a registration number exists or
  which e-mail address belongs to it.
- A password link sent for one account being usable to take over a sibling
  account that shares the same e-mail address.

## Constraints

- Django 3.2 and Python 3.9 stay. `django-oauth-toolkit` must therefore be
  pinned to 2.4.0, the last release supporting Django 3.2 (3.x requires
  Django 4.2 and Python 3.10).
- No formatting-only changes to existing code.

## Approaches

**A. `django-oauth-toolkit` inside the IS (chosen).** The most widely used
OAuth2/OIDC library for Django. Provides the authorize, token, userinfo, JWKS
and discovery endpoints, RS256 signing and client management in the Django
admin. Reuses the existing `/login/` and `Account`. Cost: a new dependency
pinned to an old major version; a future Django upgrade must upgrade it too.

**B. `django-oidc-provider`.** Smaller, OIDC only. Development has nearly
stopped, which is a risk for future Django upgrades. No advantage over A.

**C. Separate identity provider (Keycloak or Authentik).** Ready-made password
reset, MFA and UI, but another service to operate and accounts would have to
be synchronised from IS/ORIS into it. Too heavy for one club and one site.

A hand-written OIDC implementation was rejected: security risk for no benefit.

The user chose A.

## Design

### OIDC provider

- Add `django-oauth-toolkit==2.4.0`, add `oauth2_provider` to
  `INSTALLED_APPS`, mount its URLs under `/o/`.
- Enable OIDC with an RSA private key supplied through an environment variable
  (`PROJECT_OIDC_RSA_PRIVATE_KEY`). ID tokens are signed with RS256.
- Only the authorization code flow is allowed. PKCE is not required, because
  the WordPress plugin is a confidential server-side client and common plugins
  do not send PKCE by default.
- WordPress is registered as one confidential client with its exact redirect
  URI by a management command (the Django admin is not usable). The consent
  screen is skipped for it (`skip_authorization`), since it is the club's own
  site.
- Scopes: `openid`, `profile`, `email`.
- The login screen shown during the flow is the existing `/login/`.

### Claims

| Claim | Source | Notes |
| --- | --- | --- |
| `sub` | `Account.pk` as string | Stable; the registration number can change |
| `preferred_username` | `registration_number` | |
| `given_name`, `family_name`, `name` | `first_name`, `last_name` | |
| `email` | `<registration_number>@<configured domain>` | Synthetic, for every account; see below |
| `role` | `Account.role.name` | Omitted when the account has no role |

Claims are produced by a custom `OAuth2Validator` subclass and returned both in
the ID token and from the userinfo endpoint.

WordPress requires a unique e-mail address per user, while IS accounts can
share an address or have none. The user decided that the `email` claim is a
synthetic, unique address for every account, built from the registration
number and a domain taken from a setting (`PROJECT_OIDC_EMAIL_DOMAIN`). The
real address is never sent. Consequence, accepted by the user: WordPress
cannot e-mail members. `email_verified` is not asserted.

The existing IS roles are used as they are (user decision). No separate
"website role" is introduced, so a person has exactly one role, and a role
created for the website also carries IS permissions.

The role is sent as its name. WordPress maps names to WordPress roles in the
plugin configuration. Renaming a role in the IS therefore requires updating the
mapping in WordPress; this is documented rather than engineered around.

Roles are read at login time. A role change in the IS takes effect in
WordPress at the member's next login.

### Who may log in

`is_active` alone decides (user decision). Members late with payments can
still log in. Deactivating an account blocks the next login; an already open
WordPress session runs until it expires. Deactivation stays a manual
administrator action, as today.

### Password by e-mail

One flow serves both first-time setup and reset, built on Django's built-in
password reset views.

1. The login page gets a link "Nastavit / zapomenuté heslo".
2. The member enters their registration number (not an e-mail address).
3. If an active account with that number and a non-empty `email` exists, the IS
   sends a one-time link to `email` and `email2` (`Account.email_recipients`),
   like all other IS mail. `EMAIL_SKIP_REGISTRATION_NUMBERS` does not suppress
   this mail, because the member asked for it. The token is bound to that account,
   so a shared e-mail address cannot be used to reach a sibling account. The
   e-mail states the member's name and registration number so a parent can tell
   whose link it is.
4. The response page is the same whether or not an account was found.
5. The link opens a set-password form using the existing
   `AUTH_PASSWORD_VALIDATORS`. Accounts that never had a password are allowed
   through (Django's default form skips users without a usable password; this
   must be overridden).
6. After success the member is sent to the login page.

Members without an e-mail address on their account keep the current path: an
administrator sets the password.

Pages and the e-mail are in Czech and follow the existing templates.

### Closing IS access holes

Every member gaining a password makes every member a logged-in IS user, so:

- `AccountPasswordSetView` gets `PermissionsRequiredMixin` so its
  `permissions_required` is actually enforced.
- `LazyPermission` stops crashing for accounts with `role=None` (they have no
  permissions).
- All IS views are reviewed for what an ordinary member (role "Člen") can
  reach after login; any view missing its permission check is fixed. Views that
  are public by design (`AccountTransactionsEmbeddedView`,
  `AccountTransactionsView`, privacy policy, terms) are left alone.

### WordPress side

Documented in `docs/`, not built here: install the "OpenID Connect Generic"
plugin, enter the discovery endpoints, client ID and secret, set the identity
key to `sub`, turn off linking of existing users by e-mail, and map the `role`
claim to WordPress roles.

### Testing

Django tests in the existing style cover: the full authorization code flow
returning the expected claims, an inactive account being refused, the password
request not leaking account existence, the token being bound to one account
when two share an e-mail, and first-time password setup for an account with no
usable password, an ordinary member being refused by
`AccountPasswordSetView`, and an account without a role not crashing.

## Calls made by the designer (not decided by the user)

- `sub` is `Account.pk`.
- Role is sent as the role name in a single `role` claim; permissions are not
  sent.
- Consent screen skipped for the WordPress client.
- PKCE not required.
- Password link is requested by registration number and sent to both `email`
  and `email2`; the skip list does not apply.
- Members without e-mail stay on administrator-set passwords.
- The WordPress client is registered by a management command.
- The `AccountPasswordSetView` fix, the `LazyPermission` fix and the review of
  member-reachable views are in scope.
- There is no bulk "invitation" mailing; members start the flow themselves from
  the login page.

## Left to the builder

- Token lifetimes and password link lifetime (sensible defaults).
- Rate limiting of the password request form.
- Where an ordinary member lands if they log in to the IS directly rather than
  through WordPress.
- Whether logging out of WordPress also ends the IS session (RP-initiated
  logout is available in the library; enable it only if it works with the
  plugin without extra effort).
- What superusers get in the `role` claim beyond their role name, if anything.
- Exact URL names, template layout, and how the RSA key is generated and
  rotated.
