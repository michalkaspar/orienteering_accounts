from django.urls import path

from orienteering_accounts.sections.views import AccountSections, MySections, SectionsOverview

app_name = 'sections'

urlpatterns = [
    path('', SectionsOverview.as_view(), name='overview'),
    path('mine/', MySections.as_view(), name='mine'),
    path('<int:pk>/', AccountSections.as_view(), name='account'),
]
