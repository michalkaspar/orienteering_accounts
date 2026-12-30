"""djangoProject URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/3.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth.views import LogoutView
from django.urls import path, include
from oauth2_provider import urls as oauth2_urls

from orienteering_accounts.account.views import AccountLoginView, PasswordLinkRequestView, PasswordLinkSentView, \
    PasswordLinkConfirmView, LandingPageView
from orienteering_accounts.core.views import SettingsEdit, PrivacyPolicyView, TermsOfServiceView, ChangelogView

# Only what the WordPress login needs: no token revocation, introspection or RP-initiated logout.
OIDC_URL_NAMES = ['authorize', 'token', 'user-info', 'jwks-info', 'oidc-connect-discovery-info']
oidc_urlpatterns = [
    pattern for pattern in oauth2_urls.base_urlpatterns + oauth2_urls.oidc_urlpatterns
    if pattern.name in OIDC_URL_NAMES
]

urlpatterns = [
    path('login/', AccountLoginView.as_view(), name='login'),
    path('password/', PasswordLinkRequestView.as_view(), name='password_reset'),
    path('password/sent/', PasswordLinkSentView.as_view(), name='password_reset_done'),
    path('password/<uidb64>/<token>/', PasswordLinkConfirmView.as_view(), name='password_reset_confirm'),
    path('logout/', LogoutView.as_view(next_page='login'), name='logout'),
    path('', LandingPageView.as_view(), name='landing_page'),
    # Listed before the root include, so that links are generated with the accounts/ prefix
    path('accounts/', include('orienteering_accounts.account.urls')),
    path('', include('orienteering_accounts.account.urls')),  # TODO temporary: old links without the prefix
    path('settings/', SettingsEdit.as_view(), name='settings_detail'),
    path('privacy-policy/', PrivacyPolicyView.as_view(), name='privacy_policy'),
    path('terms-of-service/', TermsOfServiceView.as_view(), name='terms_of_service'),
    path('changelog/', ChangelogView.as_view(), name='changelog'),
    path('o/', include((oidc_urlpatterns, 'oauth2_provider'), namespace='oauth2_provider')),
    path('events/', include('orienteering_accounts.event.urls')),
    path('club-events/', include('orienteering_accounts.club_events.urls')),
    path('sprint-relays/', include('orienteering_accounts.sprint_relays.urls'))
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
