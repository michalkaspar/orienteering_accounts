# OpenID Connect login for the club WordPress site

The IS is an OpenID Connect provider (library `django-oauth-toolkit==2.4.0`,
mounted under `/o/`). The club WordPress site logs members in through it with
the "OpenID Connect Generic" plugin. Only the authorization code flow is used.

Only the endpoints the plugin needs are mounted: authorize, token, userinfo,
the JWKS document and the discovery document (see `orienteering_accounts/urls.py`).
Token revocation (`/o/revoke_token/`), introspection (`/o/introspect/`) and
logout (`/o/logout/`) are not mounted and return 404.

## 1. Environment variables

All three are read in `orienteering_accounts/settings/base.py`.

| Variable | Value |
| --- | --- |
| `PROJECT_OIDC_RSA_PRIVATE_KEY` | RSA private key used to sign ID tokens (RS256) |
| `PROJECT_OIDC_ISS_ENDPOINT` | Issuer URL: `https://<is-host>/o` (no trailing slash) |
| `PROJECT_OIDC_EMAIL_DOMAIN` | Domain for the synthetic e-mail addresses sent to WordPress |

All three default to an empty string. Set every one of them before use.
With an empty `PROJECT_OIDC_EMAIL_DOMAIN` the IS raises `ImproperlyConfigured`
when it builds the claims, so logins through WordPress fail instead of sending
addresses ending in `@`.

When one of the three is empty, Django's system check reports a warning that
names the variable: `account.W001` (`PROJECT_OIDC_RSA_PRIVATE_KEY`),
`account.W002` (`PROJECT_OIDC_ISS_ENDPOINT`) and `account.W003`
(`PROJECT_OIDC_EMAIL_DOMAIN`). They are warnings only and do not stop the
application. They show in `python manage.py check` and in commands that run
the checks, such as `migrate` and `runserver`. They are silenced for
`manage.py test`.

### Generating the key

    openssl genrsa 4096

Store the whole PEM (including the `-----BEGIN ...` and `-----END ...` lines)
in `PROJECT_OIDC_RSA_PRIVATE_KEY` on a single line, with every line break
written as the two characters `\n`. The settings replace `\n` with real line
breaks when they load. Keep the key secret and out of git. The value looks
like this (placeholder content, not a real key):

    PROJECT_OIDC_RSA_PRIVATE_KEY=-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA...placeholder...\n-----END RSA PRIVATE KEY-----\n

### Production settings

- `PROJECT_MAIN_DOMAIN` (the `PROJECT_DOMAIN` setting) must be the public host
  of the IS, for example `is.example.cz`, without scheme. Password links are
  built as `https://<PROJECT_MAIN_DOMAIN>/password/...`, so a wrong value sends
  members to the wrong site. Only when it is empty (local development) the
  link is built from the request.
- `PROJECT_ALLOWED_HOSTS` must list the real host names explicitly, for
  example `is.example.cz`. Never use `*`.

The issuer must match what the WordPress plugin expects. Use the same
`https://<is-host>/o` everywhere.

### E-mail domain

`PROJECT_OIDC_EMAIL_DOMAIN` is the part after the `@`. Each account gets the
address `<registration number>@<domain>` in lower case, for example
`zln8001@<domain>`. Pick a domain the club controls, or a reserved one that
cannot receive mail. See "Operating notes".

## 2. Deployment

1. Set the three variables above in the environment of the IS.
2. Install the requirements: `pip install -r requirements.txt`.
3. Apply the migrations: `python manage.py migrate` (creates the OAuth tables).
4. Restart the application.

Run `python manage.py check` and make sure it prints no `account.W00x`
warning. Then check that `https://<is-host>/o/.well-known/openid-configuration` returns a
JSON document and that its `issuer` is the value of `PROJECT_OIDC_ISS_ENDPOINT`.

### Key rotation

The library publishes the active key and any keys in its
`OIDC_RSA_PRIVATE_KEYS_INACTIVE` setting (a list of PEM strings, default empty)
in the JWKS document. Inactive keys are never used to sign, only to verify
tokens signed earlier. To rotate:

1. Generate a new key with `openssl genrsa 4096`.
2. Put the new key in `PROJECT_OIDC_RSA_PRIVATE_KEY`.
3. Add the old key to `OIDC_RSA_PRIVATE_KEYS_INACTIVE` in `OAUTH2_PROVIDER`.
4. Restart the application. Remove the old key once tokens signed with it have
   expired.

The project settings do not read `OIDC_RSA_PRIVATE_KEYS_INACTIVE` from the
environment yet, so rotation needs a change to `settings/base.py`. Without it,
replacing the key makes all tokens signed with the old key fail verification.

## 3. Registering the WordPress site

First find the redirect URI. It is the one shown on the plugin's settings page
in WordPress (`https://<web-host>/...`). Copy it from there. Only `https`
redirect URIs are accepted, and the registered URI must match exactly.

Then run, on the IS:

    python manage.py create_oidc_client --name "<client name>" --redirect-uri "<redirect URI from the plugin>"

The command prints:

    Client ID: ...
    Client secret: ...

- The client secret is shown only once, when the client is created. The IS
  stores only a hash of it. Copy it into the plugin immediately.
- Running the command again with the same `--name` updates the redirect URI of
  the existing client and does not print a secret.
- To replace a lost or leaked secret, run it again with `--rotate-secret`. It
  prints a new secret and the old one stops working. Update the plugin.
- The client is confidential, uses the authorization code grant, signs with
  RS256 and skips the consent screen.

## 4. WordPress plugin settings

Plugin: "OpenID Connect Generic". The settings are named here by purpose. Check
the labels against the installed plugin version. All endpoints are on
`https://<is-host>`.

| Purpose | Value |
| --- | --- |
| Client ID | From the command above |
| Client secret | From the command above |
| Login (authorization) endpoint | `https://<is-host>/o/authorize/` |
| Token endpoint | `https://<is-host>/o/token/` |
| Userinfo endpoint | `https://<is-host>/o/userinfo/` |
| Keys (JWKS) | `https://<is-host>/o/.well-known/jwks.json` |
| Scopes | `openid profile email` |
| Identity key | `sub` |
| Nickname key | `preferred_username` |

RP-initiated logout is not enabled in the IS. Leave the end-session endpoint
empty and leave the plugin's logout redirect setting at its default. Logging
out of WordPress does not end the IS session.

If the plugin can read a discovery document, it is at
`https://<is-host>/o/.well-known/openid-configuration`.

Other settings:

- Linking of existing WordPress users by e-mail: turn it **off**. Every member
  gets a synthetic address, so matching on e-mail would be meaningless. The
  stable identity is `sub`, which is the IS account id.
- Role mapping: WordPress must give each member the WordPress role that
  matches the `role` claim. The claim holds the name of the member's IS role,
  for example `Člen` or `Trenér`. Whether the plugin can do this by itself, or
  needs extra configuration or code, depends on the installed plugin version
  and has to be checked there. The result to achieve: the `role` claim value
  maps to a WordPress role on every login.

### Claims

Returned in the ID token and from the userinfo endpoint.

| Claim | Scope | Value |
| --- | --- | --- |
| `sub` | `openid` | Account id (stable, not the registration number) |
| `preferred_username` | `profile` | Registration number |
| `given_name`, `family_name`, `name` | `profile` | First name, last name, full name |
| `role` | `profile` | Name of the IS role; omitted when the account has no role |
| `email` | `email` | `<registration number>@<PROJECT_OIDC_EMAIL_DOMAIN>`, lower case |

IS superusers get no special treatment in WordPress. Only the name of their IS
role is sent, and no `role` claim at all if they have no role.

The scope list must contain `profile`, otherwise `role` is not sent. The real
e-mail address of the member is never sent. `email_verified` is not sent.

## 5. Operating notes

- WordPress receives a synthetic e-mail address for every member, so it cannot
  e-mail members. Do not rely on WordPress notifications to members.
- The `role` claim is the role name. If an IS role is renamed, update the role
  mapping in WordPress, or members of that role lose the mapped WordPress role
  at their next login.
- Roles are read at login. A role change in the IS applies in WordPress at the
  member's next login.
- Only active accounts can log in. Deactivating an account blocks the next
  login, the refresh of tokens and the use of its existing access token on
  the userinfo endpoint (401). A WordPress session that is already open runs
  until it expires.
- Members set their own password by e-mail at `https://<is-host>/password/`,
  using their registration number. The link goes to the e-mail addresses on the
  account. Members without an e-mail address on their account cannot use it: an
  administrator sets their password in the IS.

## 6. Tokens and password links

- The IS refuses a refresh token 30 days after it was issued
  (`REFRESH_TOKEN_EXPIRE_SECONDS`). Each refresh issues a new refresh token, so
  a member who keeps using WordPress stays signed in. A member who is away for
  more than 30 days has to sign in again.
- When a password is set, whether by the member through the e-mail link or by an
  administrator in the IS, all OAuth tokens of that account (access, refresh
  and ID tokens) and its unexchanged authorization codes are deleted. The member
  is signed out of WordPress at the next token refresh, not immediately, and only
  if the WordPress plugin refreshes tokens at all. Check that the installed
  plugin version supports refresh tokens and that the option is turned on.
  Without it a password change does not sign the member out: the WordPress
  session runs until WordPress itself ends it.
  Tokens of other accounts, including the administrator's, are not touched.
- Old tokens stay in the database until they are purged. Schedule
  `python manage.py cleartokens` to run daily (cron or the platform scheduler).
  It only removes old rows. It is housekeeping and does not enforce expiry.
- Password link limits, per registration number and overall. Beyond a limit
  the IS sends nothing and gives the same response as for any request. A
  request refused by one limit does not count against the others: only links
  that are sent count against the daily and the overall limit. A send that
  fails (for example the mail server is down) is not counted either, so the
  member can try again.

  The limits are read from environment variables. Without them the defaults
  below apply.

  | Limit | Environment variable | Default |
  | --- | --- | --- |
  | Per registration number, per hour | `PROJECT_PASSWORD_LINK_MAX_PER_HOUR` | 3 |
  | Per registration number, per 24 hours | `PROJECT_PASSWORD_LINK_MAX_PER_DAY` | 6 |
  | All numbers together, per hour | `PROJECT_PASSWORD_LINK_GLOBAL_MAX_PER_HOUR` | 100 |
