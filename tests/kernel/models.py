from django.db import models

from kernel.models import VersionedModel


class Widget(VersionedModel):
    name = models.CharField(max_length=50)
