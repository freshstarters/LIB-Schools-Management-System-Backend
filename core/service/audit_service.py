"""Immutable audit event writer."""

import ipaddress

from core.models import AuditEvent


def client_ip(request):
    """Extract and validate the client IP address from a Django or DRF request."""
    if request is None:
        return None
    django_request = getattr(request, "_request", request)
    meta = getattr(django_request, "META", None) or {}
    forwarded = meta.get("HTTP_X_FORWARDED_FOR", "")
    candidates = [part.strip() for part in forwarded.split(",") if part.strip()] if forwarded else []
    remote = str(meta.get("REMOTE_ADDR") or "").strip()
    if remote:
        candidates.append(remote)
    for raw in candidates:
        try:
            return str(ipaddress.ip_address(raw))
        except ValueError:
            continue
    return None


def mask_identifier(raw):
    """Mask an email, phone, or username so failed sign-in logs avoid PII or leaked secrets."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if "@" in text:
        local, _, domain = text.partition("@")
        prefix = local[:2] if len(local) > 2 else local[:1]
        return f"{prefix}***@{domain}"
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 7:
        return f"{text[:4]}***{text[-3:]}"
    if len(text) <= 2:
        return "*" * len(text)
    return f"{text[:2]}***{text[-1:]}"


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
    request=None,
):
    name = (actor_name or "").strip()
    if not name and actor is not None:
        name = (getattr(actor, "display_name", None) or getattr(actor, "email", "") or "").strip()
    resolved_ip = ip_address if ip_address is not None else client_ip(request)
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
        ip_address=resolved_ip,
    )


def latest_headline(
    *,
    app_scope="demo",
    roles=None,
    include_modules=None,
    exclude_modules=None,
    queryset=None,
):
    query = queryset if queryset is not None else AuditEvent.objects.filter(app_scope=app_scope)
    if include_modules is not None:
        query = query.filter(module__in=include_modules)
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
