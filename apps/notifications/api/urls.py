from django.urls import path

from apps.notifications.api import views

urlpatterns = [
    path("notifications/preferences", views.PreferencesView.as_view(), name="notif-prefs"),
    path("notifications", views.LogView.as_view(), name="notif-log"),
    path("notifications/templates", views.TemplatesView.as_view(), name="notif-templates"),
    path("notifications/unsubscribe", views.UnsubscribeView.as_view(), name="notif-unsub"),
]
