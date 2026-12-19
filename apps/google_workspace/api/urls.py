from django.urls import path

from apps.google_workspace.api import views

urlpatterns = [
    path("google/status", views.StatusView.as_view(), name="google-status"),
    path("google/connect", views.ConnectView.as_view(), name="google-connect"),
    path("google/callback", views.CallbackView.as_view(), name="google-callback"),
    path("google/connection", views.DisconnectView.as_view(), name="google-disconnect"),
    path("google/calendar/events", views.EventsView.as_view(), name="google-events"),
    path("google/calendar/conflicts", views.ConflictsView.as_view(), name="google-conflicts"),
    path("google/calendar/events/<str:event_id>", views.EventView.as_view(), name="google-event"),
    path(
        "google/calendar/events/<str:event_id>/respond",
        views.EventRespondView.as_view(),
        name="google-event-respond",
    ),
    path("google/tasks/lists", views.TaskListsView.as_view(), name="google-task-lists"),
    path("google/tasks/lists/<str:list_id>/tasks", views.TasksView.as_view(), name="google-tasks"),
    path(
        "google/tasks/lists/<str:list_id>/tasks/<str:task_id>",
        views.TaskView.as_view(),
        name="google-task",
    ),
    path(
        "google/tasks/lists/<str:list_id>/tasks/<str:task_id>/complete",
        views.TaskCompleteView.as_view(),
        name="google-task-complete",
    ),
    path("google/mail/messages", views.MessagesView.as_view(), name="google-messages"),
    path(
        "google/mail/messages/<str:message_id>", views.MessageView.as_view(), name="google-message"
    ),
    path("google/mail/drafts", views.DraftsView.as_view(), name="google-drafts"),
    path("google/mail/drafts/<uuid:draft_id>", views.DraftView.as_view(), name="google-draft"),
    path(
        "google/mail/drafts/<uuid:draft_id>/review",
        views.DraftReviewView.as_view(),
        name="google-draft-review",
    ),
    path(
        "google/mail/drafts/<uuid:draft_id>/send",
        views.DraftSendView.as_view(),
        name="google-draft-send",
    ),
]
