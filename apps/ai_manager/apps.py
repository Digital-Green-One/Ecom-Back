from django.apps import AppConfig
from django.db.models.signals import post_migrate, pre_migrate


def _drop_views(sender, using="default", **kwargs):
    from django.db import connections

    from apps.ai_manager.ai_reader import datasets

    if using == "default":
        datasets.drop_views(connections[using])


def _create_views(sender, using="default", **kwargs):
    from django.db import connections

    from apps.ai_manager.ai_reader import datasets

    if using == "default":
        datasets.create_views(connections[using])


class AiManagerConfig(AppConfig):
    name = "apps.ai_manager"
    label = "ai_manager"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        # The assistant's SQL views read other modules' tables. Drop them before any migration
        # (a table rebuild or column change would break them) and recreate them afterwards.
        pre_migrate.connect(_drop_views, sender=self, dispatch_uid="ai_reader_drop_views")
        post_migrate.connect(_create_views, sender=self, dispatch_uid="ai_reader_create_views")
