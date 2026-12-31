from django.urls import path

from orienteering_accounts.transport.views import ClubEventTransport, RaceTransport

app_name = 'transport'

urlpatterns = [
    path('<int:pk>/<uuid:key>/', RaceTransport.as_view(), name='race'),
    path('club-event/<int:pk>/', ClubEventTransport.as_view(), name='club_event'),
]
