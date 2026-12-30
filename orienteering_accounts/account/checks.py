from django.conf import settings
from django.core.checks import Warning, register

OIDC_SETTINGS = [
    ('account.W001', 'OAUTH2_PROVIDER["OIDC_RSA_PRIVATE_KEY"]', 'PROJECT_OIDC_RSA_PRIVATE_KEY'),
    ('account.W002', 'OAUTH2_PROVIDER["OIDC_ISS_ENDPOINT"]', 'PROJECT_OIDC_ISS_ENDPOINT'),
    ('account.W003', 'OIDC_EMAIL_DOMAIN', 'PROJECT_OIDC_EMAIL_DOMAIN'),
]


def _oidc_setting_value(setting):
    if setting.startswith('OAUTH2_PROVIDER'):
        return settings.OAUTH2_PROVIDER.get(setting.split('"')[1])
    return getattr(settings, setting, '')


@register()
def check_oidc_settings(app_configs, **kwargs):
    return [
        Warning(
            f'{setting} is empty.',
            hint=f'Set the {variable} environment variable, otherwise the OpenID Connect provider does not work.',
            id=check_id,
        )
        for check_id, setting, variable in OIDC_SETTINGS
        if not _oidc_setting_value(setting)
    ]
