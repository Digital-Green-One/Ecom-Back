from django.urls import path

from apps.notifications.api import newsletter, views

urlpatterns = [
    path("notifications/preferences", views.PreferencesView.as_view(), name="notif-prefs"),
    path("notifications", views.LogView.as_view(), name="notif-log"),
    path("notifications/templates", views.TemplatesView.as_view(), name="notif-templates"),
    path("notifications/unsubscribe", views.UnsubscribeView.as_view(), name="notif-unsub"),
    path("newsletter/subscribe", newsletter.SubscribeView.as_view(), name="newsletter-subscribe"),
    path("newsletter/confirm", newsletter.ConfirmView.as_view(), name="newsletter-confirm"),
    path("newsletter/unsubscribe", newsletter.UnsubscribeView.as_view(), name="newsletter-unsub"),
    path("newsletter/subscribers", newsletter.SubscribersView.as_view(), name="newsletter-list"),
    path("newsletter/stats", newsletter.SubscriberStatsView.as_view(), name="newsletter-stats"),
]
