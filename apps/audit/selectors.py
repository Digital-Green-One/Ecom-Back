from apps.audit.models import AuditLog


def list_logs(entity_type=None, entity_id=None, actor_id=None, action=None):
    qs = AuditLog.objects.all()
    if entity_type:
        qs = qs.filter(entity_type=entity_type)
    if entity_id:
        qs = qs.filter(entity_id=entity_id)
    if actor_id:
        qs = qs.filter(actor_id=actor_id)
    if action:
        qs = qs.filter(action__icontains=action)
    return qs
