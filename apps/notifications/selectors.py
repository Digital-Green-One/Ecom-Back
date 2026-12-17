from apps.notifications.models import Notification


def delivery_log(status: str | None = None, template: str | None = None):
    qs = Notification.objects.all()
    if status:
        qs = qs.filter(status=status)
    if template:
        qs = qs.filter(template=template)
    return qs
