from datetime import datetime

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.urls import reverse
from django.views.generic import UpdateView, TemplateView

from orienteering_accounts.core.changelog_data import CHANGELOG_ENTRIES, changelog_sort_key
from orienteering_accounts.core.models import Settings


class SettingsEdit(LoginRequiredMixin, UserPassesTestMixin, UpdateView):
    model = Settings
    fields = ['club_membership_deadline']
    template_name = 'core/settings_update.html'

    def test_func(self):
        # System settings are for administrators only.
        return self.request.user.is_superuser

    def get_success_url(self):
        return reverse('settings_detail')

    def get_object(self, *args, **kwargs):
        return self.model.objects.get_or_create(
            id=1,
            defaults={'club_membership_deadline': datetime(datetime.today().year, 2, 28, 23, 59, 59)}
        )[0]


class PrivacyPolicyView(TemplateView):
    template_name = 'core/privacy_policy.html'


class TermsOfServiceView(TemplateView):
    template_name = 'core/terms_of_service.html'


class ChangelogView(TemplateView):
    template_name = 'core/changelog.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['changelog_entries'] = sorted(CHANGELOG_ENTRIES, key=changelog_sort_key, reverse=True)
        return context

