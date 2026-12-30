from django.urls import path

from orienteering_accounts.club_events import views

app_name = 'club_events'

urlpatterns = [
    path('', views.ClubEventList.as_view(), name='list'),
    path('new/', views.ClubEventCreate.as_view(), name='create'),
    path('<int:pk>/', views.ClubEventDetail.as_view(), name='detail'),
    path('<int:pk>/signup/<int:account_pk>/', views.MemberSignup.as_view(), name='signup'),
    path('<int:pk>/withdraw/<int:account_pk>/', views.MemberWithdraw.as_view(), name='withdraw'),

    path('<int:pk>/edit/', views.ClubEventEdit.as_view(), name='edit'),
    path('<int:pk>/delete/', views.ClubEventDelete.as_view(), name='delete'),
    path('<int:pk>/manage/', views.ClubEventManage.as_view(), name='manage'),
    path('<int:pk>/manage/charge/', views.ClubEventCharge.as_view(), name='charge'),
    path('<int:pk>/manage/teams/', views.RelayTeams.as_view(), name='teams'),
    path('<int:pk>/manage/member/', views.LeaderAddMember.as_view(), name='add_member'),
    path('<int:pk>/manage/guest/', views.LeaderAddGuest.as_view(), name='add_guest'),
    path('<int:pk>/manage/signup/<int:signup_pk>/', views.LeaderEditSignup.as_view(), name='edit_signup'),
    path('<int:pk>/manage/signup/<int:signup_pk>/delete/', views.LeaderDeleteSignup.as_view(), name='delete_signup'),
    path('<int:pk>/manage/contacts/', views.Contacts.as_view(), name='contacts'),
    path('<int:pk>/manage/contacts.vcf', views.ContactsFile.as_view(), name='contacts_file'),
    path('<int:pk>/manage/lodging.xlsx', views.LodgingFile.as_view(), name='lodging_file'),
]
