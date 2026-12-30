# IS as OIDC Provider Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the club WordPress site log members in against the IS over OpenID Connect, with their IS role, and let every member set their own IS password by e-mail.

**Architecture:** `django-oauth-toolkit` runs inside the existing Django project and reuses `/login/` and `Account`. A custom validator adds the claims. Password setup and reset reuse Django's built-in reset views with a form keyed by registration number. Before any of that ships, the IS permission holes that become reachable once members have passwords are closed.

**Tech Stack:** Django 3.2.18, Python 3.9 (Docker), django-oauth-toolkit 2.4.0, PyJWT 2.0.1, model-bakery 1.15.0, django-redis 4.11.0.

**Spec:** `docs/superpowers/specs/2026-12-30-oidc-provider-design.md`

## Global Constraints

- **Dependency pin:** `django-oauth-toolkit==2.4.0` exactly. 3.x needs Django 4.2 and Python 3.10. Do not upgrade Django.
- **Tests run only in Docker** (`python:3.9`, see `provisioning/compose/localhost/django/Dockerfile`); the host Python cannot run Django 3.2. The repo has no committed compose file. Before Task 1, create a throwaway compose file outside the tracked tree (web + PostgreSQL + Redis, throwaway `SECRET_KEY`, Google and ORIS values) and use `python manage.py test <target>` through it. Never commit it. Record the baseline test count before Task 1.
- **No formatting-only changes.** Touch only functionally necessary lines; do not reflow, reindent or restyle surrounding code, including trailing whitespace.
- **No Claude attribution in commits or PRs.**
- **Commit style:** `type(scope): Capitalised summary`, e.g. `fix(account): Enforce permissions on password set view`.
- **Task order is a security requirement.** Task 1 must land before Task 4; members must not be able to obtain a password while the holes in Task 1 are open.
- **User-facing text is Czech**, matching existing templates. New pages extend `base.html`; new e-mails extend `emails/base.html`.
- **Test style:** `django.test.TestCase` + `model_bakery.baker`, files `orienteering_accounts/<app>/tests/test_*.py`.
- **Synthetic e-mail only.** The real `Account.email` must never appear in any token or userinfo response.

## Review Focus

1. A member deactivated after logging in to WordPress uses a refresh token: the IS must refuse it (Task 2).
2. A registration number typed in lower case or with surrounding spaces on the password form must still find the account (Task 4).
3. An authorize request with a redirect URI that is not registered must show an error and never redirect (Task 2).
4. An account with `role=None` logging in to the IS directly must not get a 500 (Task 1).
5. A password link opened a second time after the password was set must be rejected (Task 4).

## File Structure

| File | Responsibility | Task |
| --- | --- | --- |
| `orienteering_accounts/account/models.py` | `LazyPermission` fix; `Account.oidc_email`; `Account.send_password_link_email` | 1, 2, 4 |
| `orienteering_accounts/account/views.py` | Permission fix; login landing; password link views | 1, 4 |
| `orienteering_accounts/event/views.py`, `orienteering_accounts/core/views.py` | Missing permission checks | 1 |
| `orienteering_accounts/account/oidc.py` | **New.** `AccountOAuth2Validator` (claims, refresh check) | 2 |
| `orienteering_accounts/settings/base.py` | `OAUTH2_PROVIDER`, OIDC and password link settings | 2, 4 |
| `orienteering_accounts/urls.py` | `/o/` endpoints, `/password/` routes | 2, 4 |
| `orienteering_accounts/account/management/commands/create_oidc_client.py` | **New.** Register the WordPress client | 3 |
| `orienteering_accounts/account/forms.py` | `PasswordLinkRequestForm` | 4 |
| `orienteering_accounts/account/templates/registration/password_link_*.html`, `orienteering_accounts/templates/emails/password_link.html` | **New.** Pages and e-mail | 4 |
| `docs/oidc_wordpress_setup.md` | **New.** Deployment and WordPress plugin setup | 5 |

---

### Task 1: Close IS access holes

**Files:**
- Modify: `orienteering_accounts/account/models.py:35-47` (`LazyPermission.__get__`)
- Modify: `orienteering_accounts/account/views.py:65-67` (`AccountLoginView`), `:160` (`AccountPasswordSetView`)
- Modify: `orienteering_accounts/event/views.py:27,38,71` (`EventList`, `EventDetail`, `EventEntries`)
- Modify: `orienteering_accounts/core/views.py:9` (`SettingsEdit`)
- Test: `orienteering_accounts/account/tests/test_access.py` (new)

**Interfaces:**
- Produces: an ordinary member (role "Člen" with no permissions) or an account with `role=None` can log in to the IS without errors and reaches nothing but their own transactions page.

Views that stay public by design and must not be changed: `AccountTransactionsEmbeddedView`, `AccountTransactionsView`, `EventEntriesPreview`, `EventBills`, `EventBillsSuccess` (all guarded by a JWT or UUID key), `PrivacyPolicyView`, `TermsOfServiceView`, `ChangelogView`, and the three sprint-relay views.

- [ ] **Step 1: Write the failing tests**

In `test_access.py`, with `self.member = baker.make('account.Account', role=baker.make('account.Role', name='Člen'))`, `self.no_role = baker.make('account.Account', role=None)`, `self.other = baker.make('account.Account')`:

```python
def test_member_cannot_open_password_set_view_of_other_account(self):
    self.client.force_login(self.member)
    response = self.client.get(reverse('accounts:password_change', args=[self.other.pk]))
    self.assertEqual(response.status_code, 403)

def test_member_cannot_post_password_for_other_account(self):
    self.client.force_login(self.member)
    self.client.post(reverse('accounts:password_change', args=[self.other.pk]),
                     {'new_password1': 'Xk29!hdjq', 'new_password2': 'Xk29!hdjq'})
    self.other.refresh_from_db()
    self.assertFalse(self.other.check_password('Xk29!hdjq'))

def test_member_gets_403_on_event_views(self):
    event = baker.make('event.Event')
    self.client.force_login(self.member)
    for url in [reverse('events:list'), reverse('events:detail', args=[event.pk]),
                reverse('events:entries', args=[event.pk])]:
        self.assertEqual(self.client.get(url).status_code, 403, url)

def test_anonymous_is_redirected_from_settings(self):
    response = self.client.get(reverse('settings_detail'))
    self.assertRedirects(response, '/login/?next=/settings/', fetch_redirect_response=False)

def test_member_gets_403_on_settings(self):
    self.client.force_login(self.member)
    self.assertEqual(self.client.get(reverse('settings_detail')).status_code, 403)

def test_account_without_role_has_no_permissions_and_does_not_crash(self):
    self.assertFalse(self.no_role.ifperm('view_account'))
    self.client.force_login(self.no_role)
    self.assertEqual(self.client.get(reverse('accounts:list')).status_code, 403)

def test_member_lands_on_own_transactions_after_login(self):
    self.member.set_password('Xk29!hdjq'); self.member.save()
    response = self.client.post(reverse('login'), {'username': self.member.registration_number,
                                                   'password': 'Xk29!hdjq'})
    self.assertRedirects(response, reverse('accounts:transactions', args=[self.member.key]),
                         fetch_redirect_response=False)

def test_login_honours_next_parameter_for_member(self):
    # POST to /login/?next=/privacy-policy/ redirects to /privacy-policy/
```

Also add a test that an account whose role holds `edit_account` still opens `accounts:password_change` (200), and one whose role holds `edit_payment_period` still opens `settings_detail` (200).

- [ ] **Step 2: Run the tests, confirm they fail**

Run: `python manage.py test orienteering_accounts.account.tests.test_access`
Expected: failures on every test above (200 instead of 403, `AttributeError: 'NoneType' object has no attribute 'permissions'`).

- [ ] **Step 3: Fix `LazyPermission.__get__`**

When `account.role` is `None`, `_cached_perms` is `{}`. Superuser behaviour is unchanged.

- [ ] **Step 4: Add the missing permission checks**

- `AccountPasswordSetView`: bases become `LoginRequiredMixin, PermissionsRequiredMixin, PasswordChangeView`.
- `EventList`, `EventDetail`, `EventEntries`: add `PermissionsRequiredMixin` after `LoginRequiredMixin` (import from `orienteering_accounts.core.mixins`). Their `permissions_required` already exists.
- `SettingsEdit`: bases become `LoginRequiredMixin, PermissionsRequiredMixin, UpdateView`, `permissions_required = perms.payment_period_edit_perms` (the setting is the membership payment deadline; no dedicated permission exists and none is added).

- [ ] **Step 5: Member landing page**

`AccountLoginView.get_success_url(self) -> str`: if a safe `next` is present, keep Django's behaviour; otherwise, if the user passes none of `perms.account_view_perms`, return `reverse('accounts:transactions', args=[user.key])`; otherwise keep the default.

- [ ] **Step 6: Run the whole suite, confirm it passes**

Run: `python manage.py test`
Expected: baseline count plus the new tests, all passing.

- [ ] **Step 7: Commit**

`fix(account): Enforce permissions on views reachable by ordinary members`

---

### Task 2: OIDC provider and claims

**Files:**
- Modify: `requirements.txt` (add `django-oauth-toolkit==2.4.0`)
- Modify: `orienteering_accounts/settings/base.py` (`INSTALLED_APPS`, new OIDC block next to `API_SECRET`)
- Modify: `orienteering_accounts/urls.py`
- Modify: `orienteering_accounts/account/models.py` (`Account.oidc_email`)
- Create: `orienteering_accounts/account/oidc.py`
- Test: `orienteering_accounts/account/tests/test_oidc.py` (new)

**Interfaces:**
- Produces:
  - `Account.oidc_email -> str` property: `f"{registration_number}@{settings.OIDC_EMAIL_DOMAIN}".lower()`.
  - `orienteering_accounts.account.oidc.AccountOAuth2Validator(oauth2_provider.oauth2_validators.OAuth2Validator)`.
  - Endpoints under `/o/`: `authorize/`, `token/`, `userinfo/`, `.well-known/openid-configuration/`, `.well-known/jwks.json`.
  - Settings: `OIDC_EMAIL_DOMAIN` (env `PROJECT_OIDC_EMAIL_DOMAIN`), `OAUTH2_PROVIDER`.

**Settings (exact values):**

```python
OIDC_EMAIL_DOMAIN = config('PROJECT_OIDC_EMAIL_DOMAIN', default='')

OAUTH2_PROVIDER = {
    'OIDC_ENABLED': True,
    'OIDC_RSA_PRIVATE_KEY': config('PROJECT_OIDC_RSA_PRIVATE_KEY', default='').replace('\\n', '\n'),
    'OIDC_ISS_ENDPOINT': config('PROJECT_OIDC_ISS_ENDPOINT', default=''),
    'OAUTH2_VALIDATOR_CLASS': 'orienteering_accounts.account.oidc.AccountOAuth2Validator',
    'SCOPES': {'openid': 'OpenID Connect', 'profile': 'Profil', 'email': 'E-mail'},
    'PKCE_REQUIRED': False,
    'ALLOWED_REDIRECT_URI_SCHEMES': ['https'],
}
```

Token lifetimes stay at the library defaults. RP-initiated logout stays disabled (library default). `OIDC_ISS_ENDPOINT` exists because the IS sits behind a proxy and has no `SECURE_PROXY_SSL_HEADER`; production sets it to the public `https://<is-host>/o`.

**URLs:** mount only the library's `base_urlpatterns` and `oidc_urlpatterns` under `o/` with namespace `oauth2_provider`. Do **not** include `oauth2_provider.urls` whole: its `management_urlpatterns` (`/o/applications/`, `/o/authorized_tokens/`) are guarded by login only, so any member could register an OAuth client.

**Claims:**

| Claim | Value | Scope |
| --- | --- | --- |
| `sub` | `str(account.pk)` | `openid` |
| `preferred_username` | `registration_number` | `profile` |
| `given_name`, `family_name` | `first_name`, `last_name` | `profile` |
| `name` | `f"{first_name} {last_name}"` | `profile` |
| `role` | `account.role.name`; key absent when `role` is `None` | `profile` |
| `email` | `account.oidc_email` | `email` |

`email_verified` is not emitted. Claims appear in both the ID token and the userinfo response.

- [ ] **Step 1: Write the failing tests**

`test_oidc.py`. Class-level setup generates a 2048-bit RSA key (`cryptography`, a dependency of the library) and applies `override_settings(OAUTH2_PROVIDER={**settings.OAUTH2_PROVIDER, 'OIDC_RSA_PRIVATE_KEY': pem, 'ALLOWED_REDIRECT_URI_SCHEMES': ['https']}, OIDC_EMAIL_DOMAIN='clenove.example')`. `setUp` creates `Application` (confidential, authorization-code, `algorithm='RS256'`, `skip_authorization=True`, `redirect_uris='https://web.example/cb'`, known raw secret) and `self.account = baker.make('account.Account', registration_number='ZLN8001', first_name='Jan', last_name='Novák', email='rodic@example.com', role=baker.make('account.Role', name='Trenér'))`. A helper `_login_flow(scope='openid profile email') -> dict` does `force_login`, GETs `/o/authorize/`, follows the code to `/o/token/` and returns the token JSON.

```python
def test_id_token_carries_identity_and_role(self):
    claims = jwt.decode(self._login_flow()['id_token'], options={'verify_signature': False})
    self.assertEqual(claims['sub'], str(self.account.pk))
    self.assertEqual(claims['preferred_username'], 'ZLN8001')
    self.assertEqual(claims['given_name'], 'Jan')
    self.assertEqual(claims['family_name'], 'Novák')
    self.assertEqual(claims['name'], 'Jan Novák')
    self.assertEqual(claims['role'], 'Trenér')
    self.assertEqual(claims['email'], 'zln8001@clenove.example')

def test_userinfo_returns_same_claims(self): ...          # GET /o/userinfo/ with Bearer access token
def test_real_email_never_leaves_the_is(self):            # 'rodic@example.com' not in id_token claims
    ...                                                   # nor in the userinfo body
def test_account_without_role_has_no_role_claim(self):    # 'role' not in claims
def test_openid_scope_alone_gives_only_sub(self):         # no name, role, email
def test_id_token_is_signed_with_rs256(self):             # jwt.get_unverified_header(...)['alg'] == 'RS256'
def test_discovery_document_is_served(self):              # 200, 'authorization_endpoint' in JSON
def test_anonymous_authorize_redirects_to_login(self):    # 302 to /login/?next=...
def test_unregistered_redirect_uri_is_rejected(self):     # status 400, no Location header
def test_deactivated_account_is_sent_back_to_login(self):
    # force_login, set is_active=False, save; GET /o/authorize/ -> 302 to /login/
def test_refresh_token_is_refused_after_deactivation(self):
    # complete flow, deactivate, POST grant_type=refresh_token -> 400 invalid_grant
def test_management_urls_are_not_exposed(self):           # /o/applications/ -> 404
```

- [ ] **Step 2: Run, confirm failure**

Run: `python manage.py test orienteering_accounts.account.tests.test_oidc`
Expected: `ModuleNotFoundError: No module named 'oauth2_provider'`.

- [ ] **Step 3: Install and wire the library**

Add the requirement, rebuild the test image, add `'oauth2_provider'` to `INSTALLED_APPS`, add the settings block and the URLs, run `python manage.py migrate` (only the library's own migrations are applied; this project adds none).

- [ ] **Step 4: Add `Account.oidc_email`**

- [ ] **Step 5: Implement `AccountOAuth2Validator`**

Extend `oidc_claim_scope` so `role` maps to `profile`, and provide the claims through `get_additional_claims(self, request) -> dict`. Override `validate_refresh_token` to return `False` when the token's user is not active (note `Account.objects` hides inactive accounts; look the user up accordingly), unless the library already refuses it and the test passes without the override.

- [ ] **Step 6: Run the suite, confirm it passes**

Run: `python manage.py test`

- [ ] **Step 7: Commit**

`feat(auth): Add OpenID Connect provider with role claims`

---

### Task 3: Client registration command

**Files:**
- Create: `orienteering_accounts/account/management/commands/create_oidc_client.py`
- Test: `orienteering_accounts/account/tests/test_create_oidc_client.py` (new)

**Interfaces:**
- Consumes: `oauth2_provider.models.Application` from Task 2.
- Produces: `python manage.py create_oidc_client --name <name> --redirect-uri <uri> [--rotate-secret]`.

Behaviour: creates one confidential, authorization-code, RS256, `skip_authorization=True` application with that name and redirect URI and prints the client ID and the raw client secret. The library hashes the secret on save, so the raw value must be generated and printed by the command; it cannot be read back later. If an application with that name exists, the command updates its redirect URI and prints the client ID only; `--rotate-secret` additionally replaces the secret and prints the new one.

- [ ] **Step 1: Write the failing tests**

```python
def test_creates_confidential_authorization_code_client(self):
    out = StringIO()
    call_command('create_oidc_client', name='Web', redirect_uri='https://web.example/cb', stdout=out)
    app = Application.objects.get(name='Web')
    self.assertEqual(app.client_type, Application.CLIENT_CONFIDENTIAL)
    self.assertEqual(app.authorization_grant_type, Application.GRANT_AUTHORIZATION_CODE)
    self.assertEqual(app.algorithm, 'RS256')
    self.assertTrue(app.skip_authorization)
    self.assertEqual(app.redirect_uris, 'https://web.example/cb')
    self.assertIn(app.client_id, out.getvalue())

def test_printed_secret_authenticates_the_client(self): ...   # check_password(printed, app.client_secret)
def test_second_run_updates_redirect_uri_and_keeps_secret(self): ...
def test_rotate_secret_replaces_and_prints_new_secret(self): ...
def test_non_https_redirect_uri_is_refused(self): ...         # CommandError, nothing created
```

- [ ] **Step 2: Run, confirm failure** — `Unknown command: 'create_oidc_client'`.
- [ ] **Step 3: Implement the command.**
- [ ] **Step 4: Run the suite, confirm it passes.**
- [ ] **Step 5: Commit** — `feat(auth): Add command to register an OIDC client`

---

### Task 4: Password by e-mail

**Files:**
- Modify: `orienteering_accounts/account/forms.py` (`PasswordLinkRequestForm`)
- Modify: `orienteering_accounts/account/models.py` (`Account.send_password_link_email`)
- Modify: `orienteering_accounts/account/views.py`, `orienteering_accounts/urls.py`
- Modify: `orienteering_accounts/settings/base.py` (`PASSWORD_LINK_MAX_PER_HOUR = 3`)
- Modify: `orienteering_accounts/account/templates/registration/login.html` (add the link; replace the "kontaktujte správce" line's meaning only as far as needed)
- Create: `orienteering_accounts/account/templates/registration/password_link_request.html`, `password_link_sent.html`, `password_link_confirm.html`
- Create: `orienteering_accounts/templates/emails/password_link.html`
- Test: `orienteering_accounts/account/tests/test_password_link.py` (new)

**Interfaces:**
- Produces:
  - Routes in the root URLconf, using Django's standard names so the built-in views resolve them: `password/` → `password_reset`, `password/sent/` → `password_reset_done`, `password/<uidb64>/<token>/` → `password_reset_confirm`. After a successful password set the confirm view redirects to `login` with a success message; there is no separate "complete" page.
  - `PasswordLinkRequestForm(forms.Form)` with one field `registration_number`; `clean_registration_number` strips and upper-cases; `save(self, request, use_https, token_generator, **kwargs) -> None` (signature accepts everything `PasswordResetView.form_valid` passes).
  - `Account.send_password_link_email(self, url: str) -> None`: renders `emails/password_link.html` with `account` and `url`, sends to `self.email_recipients` through `email_utils.send_email`, subject `f"Nastavení hesla do IS - {self.full_name} {self.registration_number}"`. It does **not** check `skip_emails`.

Rules for `save`:
- Look the account up with `Account.objects` (active only) by registration number. Do nothing when it does not exist or `email` is empty.
- Accounts without a usable password are served like any other.
- At most `PASSWORD_LINK_MAX_PER_HOUR` e-mails per registration number per hour, counted in the Django cache (`password-link:<registration_number>`); beyond that, send nothing.
- In every case the view answers with the same redirect to `password_reset_done`.
- The link lifetime is Django's default `PASSWORD_RESET_TIMEOUT`.

The e-mail body names the member (`full_name`, `registration_number`) so a parent with several children knows whose link it is. The login page link text is "Nastavit / zapomenuté heslo". The confirm form is Django's `SetPasswordForm`; `AUTH_PASSWORD_VALIDATORS` apply.

- [ ] **Step 1: Write the failing tests**

`setUp`: `self.account = baker.make('account.Account', registration_number='ZLN8001', email='rodic@example.com', email2='')` with `set_unusable_password()`; clear the cache.

```python
def test_request_sends_link_to_account_email(self):
    self.client.post(reverse('password_reset'), {'registration_number': 'ZLN8001'})
    self.assertEqual(len(mail.outbox), 1)
    self.assertEqual(mail.outbox[0].to, ['rodic@example.com'])
    self.assertIn('ZLN8001', mail.outbox[0].body)

def test_link_goes_to_both_addresses(self): ...            # email2 set -> to == [email, email2]
def test_lowercase_and_padded_number_is_accepted(self): ... # ' zln8001 ' -> 1 mail
def test_unknown_number_gets_identical_response(self):
    known = self.client.post(reverse('password_reset'), {'registration_number': 'ZLN8001'})
    unknown = self.client.post(reverse('password_reset'), {'registration_number': 'XXX0000'})
    self.assertEqual((known.status_code, known.url), (unknown.status_code, unknown.url))
    self.assertEqual(len(mail.outbox), 1)

def test_account_without_email_gets_no_mail(self): ...
def test_inactive_account_gets_no_mail(self): ...
def test_skip_list_does_not_suppress_the_mail(self): ...   # override EMAIL_SKIP_REGISTRATION_NUMBERS
def test_fourth_request_within_hour_sends_nothing(self): ... # 4 posts -> 3 mails, same response
def test_account_without_usable_password_can_set_one(self):
    # extract link from mail, follow it, POST new_password1/2 = 'Xk29!hdjq'
    # -> redirect to login; account.check_password('Xk29!hdjq') is True
def test_weak_password_is_rejected(self): ...               # '12345678' -> form error, password unchanged
def test_link_cannot_be_used_twice(self): ...               # second visit shows the invalid-link state
def test_link_is_bound_to_one_of_two_accounts_sharing_an_email(self):
    # sibling = baker.make(..., email='rodic@example.com'); request for ZLN8001;
    # swap uidb64 in the link for the sibling's -> invalid link; sibling password unchanged
def test_login_page_links_to_password_request(self): ...
```

- [ ] **Step 2: Run, confirm failure** — `NoReverseMatch: 'password_reset'`.
- [ ] **Step 3: Implement `Account.send_password_link_email` and the e-mail template.**
- [ ] **Step 4: Implement `PasswordLinkRequestForm`.**
- [ ] **Step 5: Add the three views, routes, templates and the login page link.**

Views subclass Django's `PasswordResetView`, `PasswordResetDoneView`, `PasswordResetConfirmView`; set `form_class`, `template_name` and `success_url` only.

- [ ] **Step 6: Run the suite, confirm it passes.**
- [ ] **Step 7: Commit** — `feat(account): Let members set their password by e-mail`

---

### Task 5: Deployment and WordPress setup guide

**Files:**
- Create: `docs/oidc_wordpress_setup.md`

No tests. The guide must contain, in this order:

1. New environment variables: `PROJECT_OIDC_RSA_PRIVATE_KEY` (how to generate: `openssl genrsa 4096`, stored with `\n` escapes), `PROJECT_OIDC_ISS_ENDPOINT` (`https://<is-host>/o`), `PROJECT_OIDC_EMAIL_DOMAIN`.
2. Deployment steps: install requirements, `python manage.py migrate`.
3. Registering the site: the `create_oidc_client` command, that the secret is shown once, and `--rotate-secret`.
4. WordPress "OpenID Connect Generic" plugin settings: the five endpoint URLs under `/o/`, scopes `openid profile email`, identity key `sub`, nickname key `preferred_username`, linking existing users by e-mail **off**, and mapping the `role` claim to WordPress roles.
5. Operating notes: WordPress receives a synthetic e-mail address and cannot e-mail members; renaming an IS role requires updating the WordPress mapping; role changes and deactivation take effect at the member's next login; members without an e-mail address get their password from an administrator.

- [ ] **Step 1: Write the guide.**
- [ ] **Step 2: Commit** — `docs(auth): Describe OIDC deployment and WordPress setup`
