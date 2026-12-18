"""Role-scoped read-only audit log query service for Gojo demo."""

from uuid import UUID

from django.db.models import Q
from django.utils.dateparse import parse_date
from rest_framework.exceptions import PermissionDenied, ValidationError

from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PRINCIPAL,
    REGISTRAR,
    VP_ADMINISTRATION,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.models import AuditEvent

AUDIT_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        VP_ADMINISTRATION,
        BUSINESS_MANAGER,
    }
)

ROLE_MODULES = {
    REGISTRAR: frozenset(
        {
            "gradebook",
            "promotions",
            "waec",
            "reports",
            "admissions",
            "students",
            "classes",
            "timetable",
            "library",
        }
    ),
    VP_INSTRUCTION: frozenset(
        {
            "gradebook",
            "promotions",
            "waec",
            "reports",
            "admissions",
            "students",
            "classes",
            "timetable",
            "library",
        }
    ),
    VP_STUDENT_AFFAIRS: frozenset(
        {
            "attendance",
            "students",
            "welfare",
            "conduct",
            "transport",
        }
    ),
    VP_ADMINISTRATION: frozenset(
        {
            "staff",
            "announcements",
            "settings",
            "departments",
            "library",
            "transport",
        }
    ),
    BUSINESS_MANAGER: frozenset({"finance", "fees"}),
}


def allowed_modules_for_actor(memberships):
    """Return allowed module names for the actor, or None for Principal (all modules)."""
    roles = {row.role for row in memberships}
    if not roles.intersection(AUDIT_ROLES):
        raise PermissionDenied()
    if PRINCIPAL in roles:
        return None
    allowed = set()
    for role in roles:
        allowed.update(ROLE_MODULES.get(role, ()))
    return allowed


def _visible_campus_ids(memberships):
    granted = [row for row in memberships if row.role in AUDIT_ROLES]
    if not granted:
        return set()
    if any(row.campus_id is None for row in granted):
        return None
    return {row.campus_id for row in granted if row.campus_id is not None}


def scoped_audit_queryset(memberships):
    """Return the AuditEvent queryset strictly scoped to the actor's PRD role and campus."""
    allowed_modules = allowed_modules_for_actor(memberships)
    qs = AuditEvent.objects.select_related("actor").filter(app_scope="demo")
    if allowed_modules is not None:
        qs = qs.filter(module__in=allowed_modules)
    campus_ids = _visible_campus_ids(memberships)
    if campus_ids is not None:
        qs = qs.filter(Q(campus_id__in=campus_ids) | Q(campus_id__isnull=True))
    return qs


def filtered_audit_events(memberships, params):
    qs = scoped_audit_queryset(memberships)
    actor_param = str(params.get("actor") or "").strip()
    if actor_param:
        parsed = _try_uuid(actor_param)
        if parsed is not None:
            qs = qs.filter(actor_id=parsed)
        else:
            qs = qs.filter(
                Q(actor_name__icontains=actor_param)
                | Q(actor__email__icontains=actor_param)
            )
    module = str(params.get("module") or "").strip()
    if module:
        qs = qs.filter(module=module)
    entity_type = str(params.get("entity_type") or "").strip()
    if entity_type:
        qs = qs.filter(entity_type=entity_type)
    action = str(params.get("action") or "").strip()
    if action:
        qs = qs.filter(action=action)
    date_from = str(params.get("date_from") or "").strip()
    if date_from:
        parsed_from = parse_date(date_from)
        if parsed_from is None:
            raise ValidationError({"date_from": ["Enter a valid date (YYYY-MM-DD)."]})
        qs = qs.filter(created_at__date__gte=parsed_from)
    date_to = str(params.get("date_to") or "").strip()
    if date_to:
        parsed_to = parse_date(date_to)
        if parsed_to is None:
            raise ValidationError({"date_to": ["Enter a valid date (YYYY-MM-DD)."]})
        qs = qs.filter(created_at__date__lte=parsed_to)
    q = str(params.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(actor_name__icontains=q)
            | Q(headline__icontains=q)
            | Q(entity_type__icontains=q)
            | Q(action__icontains=q)
            | Q(module__icontains=q)
        )
    return qs


def audit_filter_metadata(memberships):
    qs = scoped_audit_queryset(memberships)
    modules = sorted(
        {m for m in qs.values_list("module", flat=True).distinct() if m}
    )
    entity_types = sorted(
        {e for e in qs.values_list("entity_type", flat=True).distinct() if e}
    )
    return {
        "available_modules": modules,
        "available_entity_types": entity_types,
    }


def audit_event_payload(row):
    return {
        "id": str(row.pk),
        "actor_id": None if row.actor_id is None else str(row.actor_id),
        "actor_name": row.actor_name or (row.actor.display_name if row.actor_id else "System"),
        "role": row.role,
        "campus_id": None if row.campus_id is None else str(row.campus_id),
        "app_scope": row.app_scope,
        "module": row.module,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "action": row.action,
        "before_json": row.before_json,
        "after_json": row.after_json,
        "headline": row.headline or f"{row.actor_name} {row.action}".strip(),
        "ip_address": row.ip_address,
        "created_at": row.created_at.isoformat(),
    }


def _try_uuid(raw):
    try:
        return UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        return None
