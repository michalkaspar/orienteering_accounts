# The OIDC settings are unset in tests (the tests that need them override them), so their startup warnings are noise.
SILENCED_SYSTEM_CHECKS = ['account.W001', 'account.W002', 'account.W003']
