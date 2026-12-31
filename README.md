# IS SKOB Zlín

Informační systém oddílu orientačního běhu SKOB Zlín. Vede účty členů a jejich platby, stará se o závody
z [ORISu](https://oris.ceskyorientak.cz/) a o klubové akce. Běží na <https://is.skob-zlin.cz>.

- [Co IS umí](#co-is-umí)
- [Jak je kód rozdělený](#jak-je-kód-rozdělený)
- [Spuštění na vlastním počítači](#spuštění-na-vlastním-počítači)
- [Testy](#testy)
- [Nastavení](#nastavení)
- [Pravidelné úlohy](#pravidelné-úlohy)
- [Vydání a nasazení](#vydání-a-nasazení)
- [Další dokumentace](#další-dokumentace)

## Co IS umí

- **Účty členů:** členové se načítají z ORISu, každý má svůj zůstatek a historii plateb. Osobní údaje se dají
  změnit v IS a zapíší se do ORISu.
- **Oddílové příspěvky:** částky podle roku a věku, výzvy a upomínky e-mailem.
- **Banka:** platby z Raiffeisenbank se samy přiřazují členům, zbytek se přiřadí ručně.
- **Závody:** závody a přihlášky z ORISu, vedoucí závodu podle pravidel, vyúčtování včetně příspěvku klubu.
- **Startovní práva:** kdo dluží moc nebo nezaplatil příspěvky, nemůže se v ORISu sám přihlašovat, dokud dluh nevyrovná.
- **Klubové akce:** přihlášky na akce mimo ORIS a skládání štafet.
- **Sprintové štafety:** generátor pořadí podle rankingu.
- **Přihlášení na klubový web:** IS je poskytovatel OpenID Connect pro WordPress.

## Jak je kód rozdělený

Django 3.2, Python 3.9, PostgreSQL a Redis (cache a rankingy). Stránky jsou šablony Djanga s Bootstrapem 5.

| Složka v `orienteering_accounts/` | Obsah |
| --- | --- |
| `account` | členové, role a oprávnění, transakce, příspěvky, přihlášení a OpenID Connect |
| `event` | závody z ORISu, vedoucí, vyúčtování |
| `entry` | přihlášky na závody a jejich náklady |
| `club_events` | klubové akce, přihlášky, štafety |
| `sprint_relays` | generátor sprintových štafet |
| `core` | společné části, odesílání e-mailů, seznam změn |
| `oris`, `rb`, `google` | klienti pro ORIS, Raiffeisenbank a Google Workspace |
| `templates`, `static` | společné šablony, e-maily, styly |
| `settings` | `base.py` pro všechny, `localhost.py` pro vývoj, `production.py` pro ostrý provoz |

Oprávnění se kontrolují podle role člena. Jejich seznam je v `account/choices.py`, role se skládají v IS v menu Účty → Role.

## Spuštění na vlastním počítači

Potřebuješ Python 3.9, PostgreSQL, Redis, `openssl` a pro sestavení `psycopg2` i překladač C a hlavičky PostgreSQL
(na Ubuntu balíčky `gcc` a `libpq-dev`). Příkazy jsou pro Linux a macOS, na Windows použij WSL.

**1. Databáze a Redis.** Když je nemáš nainstalované, stačí Docker:

```sh
docker run -d --name is-db -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=orienteering_accounts postgres:16
docker run -d --name is-redis -p 6379:6379 redis:7
```

**2. Závislosti:**

```sh
python3.9 -m venv venv
. venv/bin/activate
pip install -r requirements.txt
```

**3. Soubor `.env`** v kořeni repozitáře (git ho ignoruje):

```ini
PROJECT_ENVIRONMENT_TYPE=localhost
PROJECT_SECRET_KEY=jen-pro-vyvoj
PROJECT_ALLOWED_HOSTS=localhost,127.0.0.1
POSTGRESQL_HOST=localhost
POSTGRESQL_DATABASE=orienteering_accounts
POSTGRESQL_USER=postgres
POSTGRESQL_PASSWORD=postgres
PROJECT_REDIS_LOCATION=redis://localhost:6379
PROJECT_ORIS_URL=https://oris.ceskyorientak.cz/
PROJECT_ORIS_API_URL=https://oris.ceskyorientak.cz/API/
PROJECT_CLUB_ID=183
```

IS se bez údajů pro Google nespustí, ani když Google nepoužíváš. Pro vývoj stačí vymyšlené, tento příkaz je do `.env` připíše:

```sh
python - >> .env <<'PY'
import base64, json, subprocess
key = subprocess.check_output(['openssl', 'genrsa', '2048'], stderr=subprocess.DEVNULL, text=True)
account = {'client_email': 'dev@example.com', 'private_key': key, 'token_uri': 'https://example.com'}
print('PROJECT_GOOGLE_SERVICE_ACCOUNT_CREDENTIALS=' + base64.b64encode(json.dumps(account).encode()).decode())
PY
```

**4. Soubor `orienteering_accounts/settings/local.py`** (git ho také ignoruje). E-maily a logy se díky němu jen vypíšou
do terminálu a nikam se neposílají:

```python
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'loggers': {'orienteering_accounts': {'handlers': ['console'], 'level': 'INFO'}},
}
```

**5. Tabulky, oprávnění a první správce.** Příkaz `createsuperuser` tu nefunguje, protože účet má další povinná pole:

```sh
python manage.py migrate
python manage.py update_account_permissions
python manage.py shell <<'PY'
from orienteering_accounts.account.models import Account
admin = Account(registration_number='TZL0000', first_name='Test', last_name='Admin', gender='M', licence='C',
                born_year=1990, oris_id=0, oris_paid=0, oris_club_id=0, oris_fee=0, is_superuser=True)
admin.set_password('jen-pro-vyvoj')
admin.save()
PY
```

**6. Spuštění:**

```sh
python manage.py runserver
```

IS běží na <http://localhost:8000>, přihlásíš se číslem `TZL0000` a heslem `jen-pro-vyvoj`. Varování `W042`, `W005`
a `account.W00x` při startu nevadí.

> [!WARNING]
> Při vývoji nenastavuj klíč klubu do ORISu (`PROJECT_CLUB_KEY`), přístup do banky ani skutečné údaje pro Google.
> IS s nimi mění startovní práva v ORISu a členy ve skupinách Google, a to i při pouhém uložení transakce.

## Testy

```sh
python manage.py test                                # všechny
python manage.py test orienteering_accounts.event    # jedna aplikace
```

Testy potřebují běžící PostgreSQL a Redis a vyplněné `PROJECT_CLUB_ID`. Uživatel databáze musí mít právo vytvořit
testovací databázi. Do ORISu, banky ani Googlu se nepřipojují. Nepouštěj dvoje testy naráz nad stejným Redisem.

## Nastavení

Všechno se čte z proměnných prostředí nebo ze souboru `.env`, úplný seznam je v `settings/base.py`. Hlavní proměnné:

| Proměnná | K čemu je |
| --- | --- |
| `DJANGO_SETTINGS_MODULE` | v ostrém provozu `orienteering_accounts.settings.production`, `manage.py` jinak použije `localhost` |
| `PROJECT_SECRET_KEY`, `PROJECT_ALLOWED_HOSTS` | tajný klíč a povolené adresy Djanga |
| `PROJECT_MAIN_DOMAIN` | adresa IS bez `https://`, skládají se z ní odkazy v e-mailech |
| `POSTGRESQL_*`, `PROJECT_REDIS_LOCATION` | databáze a Redis |
| `PROJECT_ORIS_URL`, `PROJECT_ORIS_API_URL` | adresy ORISu |
| `PROJECT_CLUB_ID`, `PROJECT_CLUB_KEY` | číslo a klíč klubu v ORISu |
| `PROJECT_CREATE_ACCOUNTS_FROM_ORIS_MEMBERSHIP` | zakládat účty už podle členství v ORISu, nejen podle registrace |
| `PROJECT_CLUB_BANK_ACCOUNT_NUMBER`, `PROJECT_CLUB_BANK_CODE` | účet klubu |
| `PROJECT_RB_API_*` | přístup do API Raiffeisenbank: ID klienta, cesta k certifikátu a heslo k němu |
| `PROJECT_GOOGLE_SERVICE_ACCOUNT_CREDENTIALS`, `..._SUBJECT` | servisní účet Google (JSON v base64) a správce, za kterého jedná |
| `PROJECT_DEFAULT_FROM_EMAIL` | odesílatel e-mailů |
| `PROJECT_EVENT_PAYMENT_EMAILS_SEND_TO` | kam chodí výzvy k platbě za závody |
| `PROJECT_ACCOUNT_CREATED_EMAILS_SEND_TO` | kam chodí zprávy o nových účtech a odebraných právech |
| `PROJECT_MEMBERSHIP_CHECK_SEND_TO` | kam chodí kontrola členů, jinak platí předchozí řádek |
| `PROJECT_EMAIL_SKIP_REGISTRATION_NUMBERS` | komu IS neposílá e-maily o příspěvcích a dluzích |
| `PROJECT_API_SECRET` | podpis odkazů pro přehled účtu vložený na klubový web |
| `PROJECT_OIDC_*` | přihlášení na web, viz [docs/oidc_wordpress_setup.md](docs/oidc_wordpress_setup.md) |
| `PROJECT_SENTRY_URL`, `PROJECT_LOGTAIL_SOURCE_TOKEN` | hlášení chyb a logy |

## Pravidelné úlohy

Spouští je cron přes `python manage.py <příkaz>`. Rozvrh není v repozitáři, je v nastavení serveru.

| Příkaz | Co dělá | Jak často |
| --- | --- | --- |
| `process_events` | načte závody a přihlášky z ORISu, pošle e-maily k závodům | každých 5 minut |
| `import_accounts_from_oris` | načte členy z ORISu a založí nové účty | denně |
| `process_club_membership` | založí platební období a pošle výzvy k příspěvkům | denně |
| `process_bank_transactions` | stáhne platby z banky od posledního běhu a přiřadí je | podle serveru |
| `verify_bank_transactions` | dohledá platby za poslední den, které v IS chybí | podle serveru |
| `remove_entry_rights_in_oris` | odebere startovní práva těm, kdo nezaplatili příspěvky | podle serveru |
| `remove_from_googlespace` | odebere dlouhodobé neplatiče ze skupin Google, zaplacené vrátí | podle serveru |
| `import_ranking_from_oris` | načte rankingy ke konci minulého měsíce | měsíčně |
| `send_membership_check` | pošle přehled nesrovnalostí mezi ORISem a IS, od března | měsíčně |
| `cleartokens` | smaže prošlé tokeny přihlášení na web | denně |

Ručně se spouští `update_account_permissions` (po přidání nového oprávnění) a `create_oidc_client`
(propojení s webem). `import_accounts_from_oris` a `process_club_membership` mají přepínač `--dry-run`, který jen
vypíše, co by se stalo.

## Vydání a nasazení

Vývoj běží ve větvi `develop`, změny se posílají jako pull requesty.

1. Do `core/changelog_data.py` přibude záznam s číslem verze a stručným popisem změn pro uživatele. Je vidět v IS na `/changelog/`.
2. Verze se označí tagem `vX.Y.Z`. Postup popisuje [.claude/skills/release/SKILL.md](.claude/skills/release/SKILL.md).
3. Nasazení je samostatný ruční krok přes Ansible. Jeho nastavení v repozitáři schválně není.

Po nasazení je potřeba spustit `python manage.py migrate`, pokud ho nespouští playbook.

## Další dokumentace

- [docs/oris_api_usage.md](docs/oris_api_usage.md): kolik dotazů posíláme do ORISu a proč
- [docs/transaction_flow.md](docs/transaction_flow.md): co se stane po uložení transakce
- [docs/oidc_wordpress_setup.md](docs/oidc_wordpress_setup.md): přihlášení na klubový web přes IS
