from oauth2_provider.oauth2_validators import OAuth2Validator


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

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        # The token's user is loaded through the base manager, so a deactivated account still resolves.
        if not super().validate_refresh_token(refresh_token, client, request, *args, **kwargs):
            return False
        return request.user.is_active
