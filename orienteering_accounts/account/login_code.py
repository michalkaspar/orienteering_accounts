import enum
import hmac
import secrets

from django.conf import settings
from django.core.cache import cache

COUNT_TIMEOUT = 60 * 60


class CodeResult(enum.Enum):
    OK = 'ok'
    WRONG = 'wrong'
    INVALID = 'invalid'


class TooManyCodes(Exception):
    pass


def code_key(account_pk):
    return f'login-code:{account_pk}'


def attempts_key(account_pk):
    return f'login-code-attempts:{account_pk}'


def count_key(account_pk):
    return f'login-code-count:{account_pk}'


def generate_code():
    return f'{secrets.randbelow(10000):04d}'


def _increment_count(account_pk):
    # cache.add sets the TTL once, incr keeps it, so the counter expires.
    key = count_key(account_pk)
    cache.add(key, 0, COUNT_TIMEOUT)
    try:
        return cache.incr(key)
    except ValueError:
        # The counter expired between add and incr, so it starts again.
        cache.add(key, 0, COUNT_TIMEOUT)
        return cache.incr(key)


def issue_code(account_pk):
    """Store a new code for the account, replacing the previous one. The current code stays untouched
    when the hourly limit is reached."""
    if _increment_count(account_pk) > settings.LOGIN_CODE_MAX_PER_HOUR:
        try:
            cache.decr(count_key(account_pk))
        except ValueError:
            pass
        raise TooManyCodes()
    code = generate_code()
    timeout = settings.LOGIN_CODE_VALID_SECONDS
    # Attempts first: a check that sees the new code must also see its fresh counter.
    cache.set(attempts_key(account_pk), 0, timeout)
    cache.set(code_key(account_pk), code, timeout)
    return code


def check_code(account_pk, submitted):
    # The code is stored as plain text: with 10 000 possible values a hash protects nothing.
    code = cache.get(code_key(account_pk))
    if code is None:
        return CodeResult.INVALID
    try:
        attempts = cache.incr(attempts_key(account_pk))
    except ValueError:
        # The code was discarded or expired meanwhile: fail closed.
        return CodeResult.INVALID
    if attempts > settings.LOGIN_CODE_MAX_ATTEMPTS:
        discard_code(account_pk)
        return CodeResult.INVALID
    if hmac.compare_digest(code.encode(), str(submitted).encode()):
        # Only the request that deletes the code wins, so a code works once even when checks run in parallel.
        won = cache.delete(code_key(account_pk))
        cache.delete(attempts_key(account_pk))
        return CodeResult.OK if won else CodeResult.INVALID
    if attempts >= settings.LOGIN_CODE_MAX_ATTEMPTS:
        discard_code(account_pk)
        return CodeResult.INVALID
    return CodeResult.WRONG


def attempts_left(account_pk):
    used = cache.get(attempts_key(account_pk)) or 0
    return max(0, settings.LOGIN_CODE_MAX_ATTEMPTS - used)


def discard_code(account_pk):
    cache.delete_many([code_key(account_pk), attempts_key(account_pk)])


def mask_email(email):
    local, _, domain = email.partition('@')
    return f'{local[:1]}***@{domain}'
