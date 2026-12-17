from apps.notifications import templates
from apps.notifications.models import Notification


def delivery_log(status: str | None = None, template: str | None = None):
    qs = Notification.objects.all()
    if status:
        qs = qs.filter(status=status)
    if template:
        qs = qs.filter(template=template)
    return qs


def template_catalog() -> list[dict]:
    return [
        {"name": name, "category": templates.CATEGORY[name], "subject": subject, "body": body}
        for name, (subject, body) in templates.TEMPLATES.items()
    ]
