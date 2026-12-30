from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


class PasswordLinkTokenGenerator(PasswordResetTokenGenerator):
    """Password link token that stops working when an address the link was sent to changes."""

    def _make_hash_value(self, user, timestamp):
        # Account.EMAIL_FIELD is the registration number, so the default hash ignores both addresses.
        return f'{super()._make_hash_value(user, timestamp)}{user.email or ""}{user.email2 or ""}'


password_link_token_generator = PasswordLinkTokenGenerator()


def build_password_link(request, account) -> str:
    """Address where the member sets the password. The configured domain wins over the host of the request."""
    path = reverse('password_reset_confirm', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(account.pk)),
        'token': password_link_token_generator.make_token(account),
    })
    if settings.PROJECT_DOMAIN:
        return f'https://{settings.PROJECT_DOMAIN}{path}'
    return request.build_absolute_uri(path)
