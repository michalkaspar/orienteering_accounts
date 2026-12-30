# Mandatory E-mail 2FA per Role Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Accounts whose role is marked "require 2FA by e-mail" must enter a 4-digit code sent to `Account.email` after their password before they are logged in.

**Architecture:** `AccountLoginView.form_valid` stops before `login()` for such accounts, stores a pending login in the session and redirects to a new `LoginCodeView` at `/login/code/`. Codes, attempt counters and the hourly issue counter live in the Redis cache behind a small module, `account/login_code.py`. Nothing is authenticated until the code is accepted, so OIDC is covered without touching it.

**Tech Stack:** Django 3.2, Python 3.9, django-redis cache, model_bakery, Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-12-30-role-email-2fa-design.md`

## Global Constraints

- Code: 4 digits `0000`–`9999`, generated with `secrets`; valid 10 minutes; 3 wrong attempts invalidate it; works once; a new code invalidates the previous one.
- At most 5 codes per account per hour, counting new logins and "send again".
- The code goes to `Account.email` only, never to `email2`. `EMAIL_SKIP_REGISTRATION_NUMBERS` does not apply to this e-mail.
- Role requires 2FA and `email` is empty: no login, message to contact the club administrator.
- The account must not be authenticated (session or OIDC) before the code is accepted.
- Any failure of the cache or of sending the e-mail fails closed: no login, a friendly error, no HTTP 500.
- No new dependency.
- UI texts are Czech literals wrapped in `_()` / `{% trans %}`, informal ("ty"), like the existing login pages. Code comments and commit messages are English.
- Change only lines the feature needs. No formatting-only edits.
- Commits follow `<type>(<scope>): <Subject>` (see `git log`). Never add a Claude/Anthropic co-author or attribution line.
- Tests run only in Docker, as described in `docs/superpowers/plans/2026-12-30-oidc-provider.md` line 16 (throwaway compose file outside the tracked tree with web + PostgreSQL + Redis). Run `python manage.py test` once before Task 1 and record the baseline count.
- The changelog entry is not part of this plan. The `release` skill writes it when the version is cut.

## Review Focus

1. A code with a leading zero (`0042`) or surrounding spaces (` 0042 `) is accepted. — test in Task 3.
2. The cache is down while a code is issued or checked: no login, friendly error, no 500. — tests in Task 3.
3. Second login for the same account while the first is pending (two tabs): the newer code works, the older does not. — test in Task 2.
4. Between password and code the account is deactivated, loses its e-mail, or `/login/code/` is opened with no pending login: back to `/login/`, not logged in. — tests in Task 3.
5. Non-digit or wrong-length input (`abcd`, `12`) is a form error and does not use up an attempt. — test in Task 3.

## File Structure

| File | Responsibility |
| --- | --- |
| `orienteering_accounts/account/models.py` | `Role.requires_email_2fa`; `Account.send_login_code_email` |
| `orienteering_accounts/account/migrations/0032_role_requires_email_2fa.py` | the new column |
| `orienteering_accounts/account/login_code.py` (new) | issue / check / discard codes in the cache, mask an address |
| `orienteering_accounts/account/forms.py` | `RoleForm` field; `LoginCodeForm` |
| `orienteering_accounts/account/views.py` | `AccountLoginView.form_valid`, `LoginCodeView`, role edit warning |
| `orienteering_accounts/urls.py` | `login/code/` |
| `orienteering_accounts/settings/base.py` | three `LOGIN_CODE_*` settings |
| `orienteering_accounts/account/templates/registration/login_code.html` (new) | code page |
| `orienteering_accounts/templates/emails/login_code.html` (new) | code e-mail |
| `orienteering_accounts/account/templates/account/role/edit.html` | warning about accounts without e-mail |
| `orienteering_accounts/account/tests/test_role_2fa.py`, `test_login_code_engine.py`, `test_login_code.py` (new) | tests |

---

### Task 1: Role switch

**Files:**
- Modify: `orienteering_accounts/account/models.py:85-92` (`Role`)
- Create: `orienteering_accounts/account/migrations/0032_role_requires_email_2fa.py`
- Modify: `orienteering_accounts/account/forms.py:199-209` (`RoleForm`)
- Modify: `orienteering_accounts/account/views.py:399-406` (`RoleEditView`)
- Modify: `orienteering_accounts/account/templates/account/role/edit.html`
- Test: `orienteering_accounts/account/tests/test_role_2fa.py`

**Interfaces:**
- Produces: `Role.requires_email_2fa: bool` (default `False`).

- [ ] **Step 1: Write the failing tests**

Log the editor in the way `account/tests/test_access.py` creates an account with role permissions (`perms.role_edit_perms`).

```python
class RoleTwoFactorSwitchTestCase(TestCase):
    def test_switch_is_off_by_default(self):
        self.assertFalse(baker.make('account.Role').requires_email_2fa)

    def test_editor_can_turn_the_switch_on(self):
        role = baker.make('account.Role', name='Pokladník')
        self.client.post(reverse('accounts:role:edit', args=[role.pk]),
                         {'name': 'Pokladník', 'requires_email_2fa': 'on'})
        role.refresh_from_db()
        self.assertTrue(role.requires_email_2fa)

    def test_edit_page_lists_active_accounts_of_the_role_without_email(self):
        role = baker.make('account.Role', requires_email_2fa=True)
        baker.make('account.Account', role=role, email=None, first_name='Bez', last_name='Mailu')
        baker.make('account.Account', role=role, email='', first_name='Prázdný', last_name='Mail')
        baker.make('account.Account', role=role, email='ma@example.com', first_name='Má', last_name='Mail')
        response = self.client.get(reverse('accounts:role:edit', args=[role.pk]))
        self.assertEqual({a.first_name for a in response.context['accounts_without_email']}, {'Bez', 'Prázdný'})
        self.assertContains(response, 'Bez Mailu')
```

- [ ] **Step 2: Run to verify they fail**

Run: `python manage.py test orienteering_accounts.account.tests.test_role_2fa`
Expected: FAIL, `Role() got an unexpected keyword argument 'requires_email_2fa'` / `AttributeError`.

- [ ] **Step 3: Add the field, migration and form field**

`Role.requires_email_2fa = models.BooleanField(default=False, verbose_name=_("Vyžadovat při přihlášení kód z e-mailu"), help_text=_("Po zadání hesla přijde členům s touto rolí na e-mail čtyřmístný kód. Kdo nemá v ISu e-mail, nepřihlásí se."))`.
Generate the migration with `python manage.py makemigrations account -n role_requires_email_2fa`. Add `'requires_email_2fa'` to `RoleForm.Meta.fields`.

- [ ] **Step 4: Add the warning to the role edit page**

`RoleEditView.get_context_data` adds `accounts_without_email`: active accounts of `self.object` whose `email` is `NULL` or `''`, ordered by `last_name`, `first_name`. `account/role/edit.html` shows, above the form fields and only when the list is not empty, an `alert alert-warning` with the text `S povinným kódem z e-mailu se nepřihlásí členové bez e-mailu:` followed by their full names. The warning is shown whether or not the switch is currently on.

- [ ] **Step 5: Run to verify they pass**

Run: `python manage.py test orienteering_accounts.account.tests.test_role_2fa`
Expected: PASS (3 tests).

- [ ] **Step 6: Commit**

```bash
git add orienteering_accounts/account
git commit -m "feat(account): Add the e-mail 2FA switch to roles"
```

---

### Task 2: Code engine

**Files:**
- Create: `orienteering_accounts/account/login_code.py`
- Modify: `orienteering_accounts/settings/base.py` (after line 325)
- Test: `orienteering_accounts/account/tests/test_login_code_engine.py`

**Interfaces:**
- Produces, in `orienteering_accounts.account.login_code`:
  - `class CodeResult(enum.Enum)`: `OK`, `WRONG`, `INVALID`
  - `class TooManyCodes(Exception)`
  - `generate_code() -> str` — 4 characters, zero-padded, from `secrets.randbelow(10000)`
  - `issue_code(account_pk: int) -> str` — raises `TooManyCodes`; replaces any previous code and resets its attempts
  - `check_code(account_pk: int, submitted: str) -> CodeResult`
  - `attempts_left(account_pk: int) -> int`
  - `discard_code(account_pk: int) -> None`
  - `mask_email(email: str) -> str`
  - Cache errors propagate to the caller.
- Produces, in settings: `LOGIN_CODE_VALID_SECONDS` (600), `LOGIN_CODE_MAX_ATTEMPTS` (3), `LOGIN_CODE_MAX_PER_HOUR` (5), read with `config('PROJECT_LOGIN_CODE_...', default=..., cast=int)`.

- [ ] **Step 1: Write the failing tests**

`setUp` and `tearDown` call `cache.clear()`. `PK = 7`. Patch `login_code.generate_code` where a known code is needed.

```python
def test_generated_code_is_four_digits_with_leading_zeros(self):
    with mock.patch('orienteering_accounts.account.login_code.secrets.randbelow', return_value=42):
        self.assertEqual(login_code.generate_code(), '0042')

def test_right_code_is_ok_and_works_only_once(self):
    code = login_code.issue_code(PK)
    self.assertEqual(login_code.check_code(PK, code), CodeResult.OK)
    self.assertEqual(login_code.check_code(PK, code), CodeResult.INVALID)

def test_third_wrong_attempt_invalidates_the_code(self):
    with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value='1234'):
        login_code.issue_code(PK)
    self.assertEqual(login_code.check_code(PK, '0000'), CodeResult.WRONG)
    self.assertEqual(login_code.attempts_left(PK), 2)
    self.assertEqual(login_code.check_code(PK, '0000'), CodeResult.WRONG)
    self.assertEqual(login_code.check_code(PK, '0000'), CodeResult.INVALID)
    self.assertEqual(login_code.check_code(PK, '1234'), CodeResult.INVALID)

def test_code_expires_after_ten_minutes(self):
    # assert the TTL instead of sleeping
    login_code.issue_code(PK)
    self.assertTrue(590 < cache.ttl(login_code.code_key(PK)) <= 600)

def test_check_without_a_code_is_invalid(self):
    self.assertEqual(login_code.check_code(PK, '1234'), CodeResult.INVALID)

def test_new_code_replaces_the_previous_one_and_resets_attempts(self):
    with mock.patch('orienteering_accounts.account.login_code.generate_code', side_effect=['1111', '2222']):
        login_code.issue_code(PK)
        login_code.check_code(PK, '0000')
        login_code.issue_code(PK)
    self.assertEqual(login_code.attempts_left(PK), 3)
    self.assertEqual(login_code.check_code(PK, '1111'), CodeResult.WRONG)
    self.assertEqual(login_code.check_code(PK, '2222'), CodeResult.OK)

def test_sixth_code_within_an_hour_is_refused_and_keeps_the_fifth_valid(self):
    codes = [login_code.issue_code(PK) for _ in range(5)]
    with self.assertRaises(TooManyCodes):
        login_code.issue_code(PK)
    self.assertEqual(login_code.check_code(PK, codes[-1]), CodeResult.OK)

def test_limit_is_per_account(self):
    for _ in range(5):
        login_code.issue_code(PK)
    login_code.issue_code(PK + 1)

def test_discard_removes_the_code(self):
    code = login_code.issue_code(PK)
    login_code.discard_code(PK)
    self.assertEqual(login_code.check_code(PK, code), CodeResult.INVALID)

def test_mask_email(self):
    self.assertEqual(login_code.mask_email('jan.novak@seznam.cz'), 'j***@seznam.cz')
    self.assertEqual(login_code.mask_email('a@b.cz'), 'a***@b.cz')
```

- [ ] **Step 2: Run to verify they fail**

Run: `python manage.py test orienteering_accounts.account.tests.test_login_code_engine`
Expected: FAIL with `ImportError` (no module `login_code`).

- [ ] **Step 3: Add the settings and implement `login_code.py`**

Three cache keys per account, exposed as `code_key(pk)`, `attempts_key(pk)`, `count_key(pk)`:
`login-code:{pk}` (the code, TTL `LOGIN_CODE_VALID_SECONDS`), `login-code-attempts:{pk}` (same TTL), `login-code-count:{pk}` (TTL 3600).

- Hourly counter: same `cache.add` + `cache.incr` pattern as `PasswordLinkRequestForm.save` (`account/forms.py:62-78`), including the retry when the key expires between the two calls. Over the limit: decrement back and raise `TooManyCodes` without touching the current code.
- `check_code`: no code in cache → `INVALID`. Otherwise increment the attempts counter first (atomic `cache.incr`), then compare with `hmac.compare_digest`. Match → delete both keys, `OK`. No match and counter `>= LOGIN_CODE_MAX_ATTEMPTS` → delete both keys, `INVALID`. Otherwise `WRONG`.
- The code is stored as plain text: with 10 000 possible values a hash protects nothing.

- [ ] **Step 4: Run to verify they pass**

Run: `python manage.py test orienteering_accounts.account.tests.test_login_code_engine`
Expected: PASS (10 tests).

- [ ] **Step 5: Commit**

```bash
git add orienteering_accounts/account/login_code.py orienteering_accounts/account/tests/test_login_code_engine.py orienteering_accounts/settings/base.py
git commit -m "feat(account): Add one-time login codes kept in the cache"
```

---

### Task 3: Login flow and e-mail

**Files:**
- Modify: `orienteering_accounts/account/models.py` (next to `send_password_link_email`, line ~911)
- Create: `orienteering_accounts/templates/emails/login_code.html`
- Modify: `orienteering_accounts/account/forms.py` (add `LoginCodeForm`)
- Modify: `orienteering_accounts/account/views.py:112-122` (`AccountLoginView`), add `LoginCodeView`
- Modify: `orienteering_accounts/urls.py:34` (add the route after `login/`)
- Create: `orienteering_accounts/account/templates/registration/login_code.html`
- Test: `orienteering_accounts/account/tests/test_login_code.py`

**Interfaces:**
- Consumes: `Role.requires_email_2fa` (Task 1); everything in Task 2's Produces block.
- Produces:
  - `Account.send_login_code_email(self, code: str) -> None` — to `[self.email]`, subject `f"Kód pro přihlášení do IS - {self.full_name} {self.registration_number}"`, template `emails/login_code.html` with context `account`, `code`, `valid_minutes`.
  - `LoginCodeForm(forms.Form)` with one field `code`.
  - `default_login_url(account) -> str` in `views.py`: the non-`next` part of today's `AccountLoginView.get_success_url`.
  - URL name `login_code`, path `login/code/`.
  - Session key `login_code_pending`: `{'account_pk': int, 'backend': str, 'next': str}` (`next` is `''` or the already validated result of `LoginView.get_redirect_url()`).

**Fixed copy** (tests assert on the bold parts):
- No e-mail: `K tvé roli je povinný kód z e-mailu, ale v ISu nemáš uložený e-mail. **Ozvi se správci klubu.**`
- Limit: `**Příliš mnoho kódů** za poslední hodinu. Zkus to později.`
- Send or cache failure: `Kód se **nepodařilo odeslat**. Zkus to za chvíli znovu.`
- Wrong code: `Kód nesedí. **Zbývá pokusů: {n}.**`
- Invalidated / expired / no pending login: `**Kód už neplatí.** Přihlas se znovu.`
- Resent: `Poslali jsme ti nový kód.`

- [ ] **Step 1: Write the failing tests**

Fixture: `cache.clear()` in `setUp`/`tearDown`; `self.role = baker.make('account.Role', requires_email_2fa=True)`; account `ZLN8001`, `email='clen@example.com'`, `email2='druhy@example.com'`, `role=self.role`, password `PASSWORD`. Helpers:

```python
def enter_password(self, next_url=None, code='0042'):
    url = reverse('login') + (f'?next={next_url}' if next_url else '')
    with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value=code):
        return self.client.post(url, {'username': 'ZLN8001', 'password': PASSWORD})

def enter_code(self, code, **extra):
    return self.client.post(reverse('login_code'), {'code': code, **extra})

def logged_in(self):
    return '_auth_user_id' in self.client.session
```

Tests (each one method; names are the behavior):

```python
def test_role_without_switch_logs_in_with_password_only(self):
    self.role.requires_email_2fa = False; self.role.save()
    self.enter_password()
    self.assertTrue(self.logged_in()); self.assertEqual(len(mail.outbox), 0)

def test_account_without_role_logs_in_with_password_only(self): ...   # role=None, same assertions

def test_password_alone_does_not_log_in_and_sends_the_code_to_email_only(self):
    response = self.enter_password()
    self.assertRedirects(response, reverse('login_code'))
    self.assertFalse(self.logged_in())
    self.assertEqual(len(mail.outbox), 1)
    self.assertEqual(mail.outbox[0].to, ['clen@example.com'])
    self.assertEqual(mail.outbox[0].cc + mail.outbox[0].bcc, [])
    self.assertIn('0042', mail.outbox[0].body)

def test_code_page_shows_the_masked_address(self):
    self.enter_password()
    self.assertContains(self.client.get(reverse('login_code')), 'c***@example.com')

def test_right_code_logs_in(self):
    self.enter_password()
    response = self.enter_code('0042')
    self.assertTrue(self.logged_in())
    self.assertRedirects(response, reverse('accounts:transactions', args=[self.account.key]))
    self.assertNotIn('login_code_pending', self.client.session)

def test_code_with_spaces_around_is_accepted(self):          # Review Focus 1
    self.enter_password(); self.enter_code(' 0042 '); self.assertTrue(self.logged_in())

def test_next_url_survives_the_code_step(self):               # OIDC continues
    self.enter_password(next_url='/o/authorize/?client_id=x')
    self.assertRedirects(self.enter_code('0042'), '/o/authorize/?client_id=x', fetch_redirect_response=False)

def test_external_next_url_is_dropped(self):
    self.enter_password(next_url='https://evil.example/')
    self.assertRedirects(self.enter_code('0042'), reverse('accounts:transactions', args=[self.account.key]))

def test_oidc_authorize_is_not_reachable_between_password_and_code(self):
    self.enter_password()
    response = self.client.get('/o/authorize/?client_id=x&response_type=code')
    self.assertEqual(response.status_code, 302); self.assertIn('/login/', response['Location'])

def test_wrong_code_shows_remaining_attempts(self):
    self.enter_password()
    response = self.enter_code('9999')
    self.assertContains(response, 'Zbývá pokusů: 2.'); self.assertFalse(self.logged_in())

def test_third_wrong_code_sends_back_to_password(self):
    self.enter_password()
    for _ in range(2): self.enter_code('9999')
    response = self.client.post(reverse('login_code'), {'code': '9999'}, follow=True)
    self.assertRedirects(response, reverse('login')); self.assertContains(response, 'Kód už neplatí.')
    self.enter_code('0042'); self.assertFalse(self.logged_in())
    self.assertNotIn('login_code_pending', self.client.session)

def test_malformed_code_is_a_form_error_and_uses_no_attempt(self):   # Review Focus 5
    self.enter_password()
    for bad in ('abcd', '12', '12345'):
        self.assertEqual(self.enter_code(bad).status_code, 200)
    self.assertEqual(login_code.attempts_left(self.account.pk), 3)

def test_expired_code_sends_back_to_password(self):
    self.enter_password(); login_code.discard_code(self.account.pk)
    self.assertRedirects(self.enter_code('0042'), reverse('login')); self.assertFalse(self.logged_in())

def test_code_cannot_be_used_twice(self):
    self.enter_password(); self.enter_code('0042'); self.client.logout()
    self.enter_code('0042'); self.assertFalse(self.logged_in())

def test_send_again_sends_a_new_code_and_kills_the_old_one(self):
    self.enter_password(code='0042')
    with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value='7777'):
        response = self.client.post(reverse('login_code'), {'resend': '1'}, follow=True)
    self.assertContains(response, 'Poslali jsme ti nový kód.')
    self.assertEqual(len(mail.outbox), 2); self.assertIn('7777', mail.outbox[1].body)
    self.enter_code('0042'); self.assertFalse(self.logged_in())
    self.enter_code('7777'); self.assertTrue(self.logged_in())

def test_sixth_code_in_an_hour_is_refused(self):
    for _ in range(5): self.enter_password()
    response = self.enter_password()
    self.assertContains(response, 'Příliš mnoho kódů'); self.assertEqual(len(mail.outbox), 5)

def test_send_again_counts_toward_the_hourly_limit(self):
    self.enter_password()
    for _ in range(4): self.client.post(reverse('login_code'), {'resend': '1'})
    response = self.client.post(reverse('login_code'), {'resend': '1'}, follow=True)
    self.assertContains(response, 'Příliš mnoho kódů'); self.assertEqual(len(mail.outbox), 5)

def test_account_without_email_is_refused(self):
    for empty in (None, ''):
        with self.subTest(email=empty):
            Account.objects.filter(pk=self.account.pk).update(email=empty)
            response = self.enter_password()
            self.assertContains(response, 'Ozvi se správci klubu.')
            self.assertFalse(self.logged_in()); self.assertEqual(len(mail.outbox), 0)

def test_wrong_password_never_reaches_the_code_step(self):
    self.client.post(reverse('login'), {'username': 'ZLN8001', 'password': 'spatne'})
    self.assertEqual(len(mail.outbox), 0); self.assertNotIn('login_code_pending', self.client.session)

def test_failed_send_does_not_log_in(self):
    with mock.patch('orienteering_accounts.account.models.email_utils.send_email', side_effect=OSError('smtp down')):
        response = self.enter_password()
    self.assertEqual(response.status_code, 200); self.assertContains(response, 'nepodařilo odeslat')
    self.assertFalse(self.logged_in()); self.assertNotIn('login_code_pending', self.client.session)

def test_cache_failure_while_issuing_does_not_log_in(self):       # Review Focus 2
    with mock.patch('orienteering_accounts.account.login_code.cache.add', side_effect=ConnectionError('redis down')):
        response = self.enter_password()
    self.assertEqual(response.status_code, 200); self.assertFalse(self.logged_in())

def test_cache_failure_while_checking_does_not_log_in(self):      # Review Focus 2
    self.enter_password()
    with mock.patch('orienteering_accounts.account.login_code.cache.get', side_effect=ConnectionError('redis down')):
        response = self.enter_code('0042')
    self.assertLess(response.status_code, 500); self.assertFalse(self.logged_in())

def test_code_page_without_pending_login_goes_to_login(self):     # Review Focus 4
    self.assertRedirects(self.client.get(reverse('login_code')), reverse('login'))
    self.assertRedirects(self.enter_code('0042'), reverse('login'))

def test_account_deactivated_before_the_code_is_not_logged_in(self):   # Review Focus 4
    self.enter_password(); Account.all_objects.filter(pk=self.account.pk).update(is_active=False)
    self.enter_code('0042'); self.assertFalse(self.logged_in())

def test_account_that_lost_its_email_before_the_code_is_not_logged_in(self):   # Review Focus 4
    self.enter_password(); Account.objects.filter(pk=self.account.pk).update(email=None)
    self.enter_code('0042'); self.assertFalse(self.logged_in())

def test_email_explains_what_to_do_when_not_logging_in(self):
    self.enter_password()
    self.assertIn('10 minut', mail.outbox[0].body); self.assertIn('změň si heslo', mail.outbox[0].body)
    self.assertEqual(mail.outbox[0].subject, f'Kód pro přihlášení do IS - {self.account.full_name} ZLN8001')

def test_skip_list_does_not_suppress_the_code(self):
    with override_settings(EMAIL_SKIP_REGISTRATION_NUMBERS=['ZLN8001']):
        self.enter_password()
    self.assertEqual(len(mail.outbox), 1)
```

- [ ] **Step 2: Run to verify they fail**

Run: `python manage.py test orienteering_accounts.account.tests.test_login_code`
Expected: FAIL, `NoReverseMatch: 'login_code'`.

- [ ] **Step 3: E-mail**

`Account.send_login_code_email` per the Interfaces block; `valid_minutes = settings.LOGIN_CODE_VALID_SECONDS // 60`. Template extends `emails/base.html`, same tone as `emails/password_link.html`: greeting, who is logging in (full name and registration number), the code on its own line in `<strong>`, `Kód platí {{ valid_minutes }} minut a jde použít jen jednou.`, and `Pokud se právě nepřihlašuješ, někdo zná tvoje heslo. Kód nikomu nedávej a změň si heslo.` with a link to the password page built like the password link e-mail builds its URL (`settings.PROJECT_DOMAIN`, https).

- [ ] **Step 4: `LoginCodeForm`**

`code = forms.CharField(label=_('Kód z e-mailu'), strip=True, validators=[RegexValidator(r'^\d{4}$', _('Kód má čtyři číslice.'))])`, widget `TextInput` with `class="form-control"`, `inputmode="numeric"`, `autocomplete="one-time-code"`, `maxlength="4"`, `autofocus`. Do not use `IntegerField`: it drops leading zeros.

- [ ] **Step 5: `AccountLoginView.form_valid`**

Move the non-`next` branch of `get_success_url` into module-level `default_login_url(account) -> str` and call it from `get_success_url`. Override `form_valid(self, form)`:

1. `account = form.get_user()`. Role missing or `requires_email_2fa` false → `return super().form_valid(form)`.
2. `account.email` empty → `form.add_error(None, <no e-mail copy>)`, `return self.form_invalid(form)`.
3. `login_code.issue_code(account.pk)`; `TooManyCodes` → form error with the limit copy.
4. `account.send_login_code_email(code)`. Any exception from steps 3–4 → `logger.exception`, `login_code.discard_code` (itself guarded), form error with the send-failure copy.
5. Set `request.session['login_code_pending']` per the Interfaces block (`backend` = `account.backend`, `next` = `self.get_redirect_url()`), redirect to `login_code`.

`login()` is not called anywhere in this method.

- [ ] **Step 6: `LoginCodeView(FormView)` and its template**

`template_name = 'registration/login_code.html'`, `form_class = LoginCodeForm`. Shared start of `get` and `post`: read the pending entry; load the account with `Account.objects` (active only) and require a non-empty `email` and a role with the switch still on; otherwise pop the pending entry, `messages.error(<invalid copy>)`, redirect to `login`.

- `POST` with `resend`: issue + send as in Step 5 (extract a shared helper used by both views); success → `messages.success(<resent copy>)`, redirect to `login_code`; `TooManyCodes` → `messages.error(<limit copy>)`, redirect to `login_code`; other failure → send-failure copy, redirect to `login_code`.
- `form_valid`: `check_code(pk, form.cleaned_data['code'])`.
  - `OK` → pop pending, `login(request, account, backend=pending['backend'])`, redirect to `pending['next'] or default_login_url(account)`.
  - `WRONG` → `form.add_error('code', <wrong copy with attempts_left>)`, re-render.
  - `INVALID` → pop pending, `messages.error(<invalid copy>)`, redirect to `login`.
  - Exception from the cache → `logger.exception`, non-field form error with the send-failure copy's neutral variant `Ověření se teď nepovedlo. Zkus to za chvíli znovu.`, re-render.
- Context: `masked_email = login_code.mask_email(account.email)`, `valid_minutes`.

Template: copy the structure of `registration/password_link_request.html` (logo, `panel`, `h1` `Ověření kódem`), a sentence `Na {{ masked_email }} jsme poslali čtyřmístný kód. Platí {{ valid_minutes }} minut.`, non-field errors like `login.html`, the `code` field, submit `Přihlásit se`; a second small form with only the CSRF token and `<button name="resend" value="1" class="btn btn-link">Poslat kód znovu</button>`; link `Zpět na přihlášení`. If `base.html` does not already render `messages` on the login layout, render them in this template and in `registration/login.html` (check how the `PasswordLinkConfirmView` success message reaches `login.html` and reuse that).

Add `path('login/code/', LoginCodeView.as_view(), name='login_code')` to `orienteering_accounts/urls.py`.

- [ ] **Step 7: Run to verify they pass**

Run: `python manage.py test orienteering_accounts.account.tests.test_login_code`
Expected: PASS (27 tests).

- [ ] **Step 8: Run the whole suite**

Run: `python manage.py test`
Expected: PASS, baseline count + 40. `test_password_link`, `test_oidc` and `test_access` unchanged and green.

- [ ] **Step 9: Commit**

```bash
git add orienteering_accounts
git commit -m "feat(auth): Ask roles with e-mail 2FA for a code after the password"
```
