from datetime import timedelta

from django.utils import timezone
from oauth2_provider.models import AccessToken, Grant, IDToken, RefreshToken
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.settings import oauth2_settings


def revoke_oauth_tokens(account):
    """Sign the account out of every relying party: delete all its tokens and unexchanged authorization codes."""
    # RefreshToken.access_token is SET_NULL, so refresh tokens do not die with their access tokens.
    # An access token does not delete its ID token (the cascade runs the other way), so each model is cleared.
    RefreshToken.objects.filter(user=account).delete()
    AccessToken.objects.filter(user=account).delete()
    IDToken.objects.filter(user=account).delete()
    Grant.objects.filter(user=account).delete()


class AccountOAuth2Validator(OAuth2Validator):
    oidc_claim_scope = {**OAuth2Validator.oidc_claim_scope, "role": "profile"}

    def get_additional_claims(self, request):
        account = request.user
        claims = {
            "preferred_username": account.registration_number,
            "given_name": account.first_name,
            "family_name": account.last_name,
            "name": account.full_name,
            "email": account.oidc_email,
        }
        if account.role is not None:
            claims["role"] = account.role.name
        return claims

    def validate_user(self, username, password, client, request, *args, **kwargs):
        # The password grant would log in on password alone and skip the e-mail code.
        return False

    def validate_code(self, client_id, code, client, request, *args, **kwargs):
        # The grant's user is loaded through the base manager, so a deactivated account still resolves.
        if not super().validate_code(client_id, code, client, request, *args, **kwargs):
            return False
        return request.user.is_active

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        # The token's user is loaded through the base manager, so a deactivated account still resolves.
        if not super().validate_refresh_token(refresh_token, client, request, *args, **kwargs):
            return False
        # The library never checks REFRESH_TOKEN_EXPIRE_SECONDS on use. Each refresh issues a new token,
        # so the lifetime runs from the last refresh.
        lifetime = oauth2_settings.REFRESH_TOKEN_EXPIRE_SECONDS
        if lifetime is not None:
            created = request.refresh_token_instance.created
            if created + timedelta(seconds=lifetime) < timezone.now():
                return False
        return request.user.is_active

    def validate_bearer_token(self, token, scopes, request):
        # The access token's user is loaded through the base manager, so a deactivated account still resolves.
        if not super().validate_bearer_token(token, scopes, request):
            return False
        return request.user.is_active
