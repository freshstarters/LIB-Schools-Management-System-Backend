"""Immutable audit event writer."""

from core.models import AuditEvent


def write_audit_event(
    *,
    actor=None,
    actor_name="",
    role="",
    campus_id=None,
    app_scope="",
    module="",
    entity_type,
    entity_id="",
    action,
    before_json=None,
    after_json=None,
    headline="",
    ip_address=None,
):
    name = (actor_name or "").strip()
    if not name and actor is not None:
        name = (getattr(actor, "display_name", None) or getattr(actor, "email", "") or "").strip()
    return AuditEvent.objects.create(
        actor=actor,
        actor_name=name,
        role=role or "",
        campus_id=campus_id,
        app_scope=app_scope or "",
        module=module or "",
        entity_type=entity_type,
        entity_id=str(entity_id or ""),
        action=action,
        before_json=before_json,
        after_json=after_json,
        headline=headline or f"{name} {action}".strip(),
        ip_address=ip_address,
    )


def latest_headline(*, app_scope="demo", roles=None, exclude_modules=None):
    query = AuditEvent.objects.filter(app_scope=app_scope)
    if exclude_modules:
        query = query.exclude(module__in=exclude_modules)
    row = query.first()
    if row is None:
        return None
    return {
        "id": str(row.pk),
        "headline": row.headline or f"{row.actor_name} · {row.action}",
        "actor_name": row.actor_name,
        "role": row.role,
        "module": row.module,
        "created_at": row.created_at.isoformat(),
    }
