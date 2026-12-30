from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from orienteering_accounts.account import login_code
from orienteering_accounts.account.login_code import CodeResult, TooManyCodes

PK = 7


class LoginCodeEngineTestCase(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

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
        # Assert the TTL instead of sleeping.
        login_code.issue_code(PK)
        self.assertTrue(590 < cache.ttl(login_code.code_key(PK)) <= 600)

    def test_hourly_counter_expires_after_an_hour(self):
        login_code.issue_code(PK)
        self.assertTrue(3590 < cache.ttl(login_code.count_key(PK)) <= 3600)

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

    def test_correct_code_beyond_the_attempt_limit_is_invalid(self):
        # A concurrent request read the code before it was discarded, so its counter is past the limit.
        with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value='1234'):
            login_code.issue_code(PK)
        cache.set(login_code.attempts_key(PK), 3, 600)
        self.assertEqual(login_code.check_code(PK, '1234'), CodeResult.INVALID)
        self.assertIsNone(cache.get(login_code.code_key(PK)))

    def test_stale_read_after_discard_stays_invalid(self):
        with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value='1234'):
            login_code.issue_code(PK)
        with mock.patch('orienteering_accounts.account.login_code.cache.get', return_value='1234'):
            for _ in range(3):
                login_code.check_code(PK, '0000')
            self.assertEqual(login_code.check_code(PK, '1234'), CodeResult.INVALID)

    def test_correct_code_already_taken_by_a_concurrent_winner_is_invalid(self):
        with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value='1234'):
            login_code.issue_code(PK)
        cache.delete(login_code.code_key(PK))
        with mock.patch('orienteering_accounts.account.login_code.cache.get', return_value='1234'):
            self.assertEqual(login_code.check_code(PK, '1234'), CodeResult.INVALID)

    def test_mask_email(self):
        self.assertEqual(login_code.mask_email('jan.novak@seznam.cz'), 'j***@seznam.cz')
        self.assertEqual(login_code.mask_email('a@b.cz'), 'a***@b.cz')
