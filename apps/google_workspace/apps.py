from django.apps import AppConfig


class GoogleWorkspaceConfig(AppConfig):
    name = "apps.google_workspace"
    label = "google_workspace"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from apps.google_workspace import checks  # noqa: F401 - registers the system check
