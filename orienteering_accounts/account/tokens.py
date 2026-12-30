from django.contrib.auth.tokens import PasswordResetTokenGenerator


class PasswordLinkTokenGenerator(PasswordResetTokenGenerator):
    """Password link token that stops working when an address the link was sent to changes."""

    def _make_hash_value(self, user, timestamp):
        # Account.EMAIL_FIELD is the registration number, so the default hash ignores both addresses.
        return f'{super()._make_hash_value(user, timestamp)}{user.email or ""}{user.email2 or ""}'


password_link_token_generator = PasswordLinkTokenGenerator()
